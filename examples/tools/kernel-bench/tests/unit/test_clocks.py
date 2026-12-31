"""The SM clock kept with a case's rounds: parsing nvidia-smi output,
decoding the clock event reasons, the sampler with a fake nvidia-smi, the
record field and the compare warning."""

import os
import stat
from types import SimpleNamespace

from conftest import load, make_record

clocks = load("backends.cuda.clocks")
compare = load("compare")
record = load("record")
runner = load("runner")

from test_measurement import SHAPE, FakeAutotuner, FakeDevice, FakeImpl, _fake_interleaved, make_ctx, make_opts


def test_parse_line_reads_a_sample_and_skips_what_is_not_one():
    assert clocks.parse_line("1980, 0x0000000000000000\n") == (1980.0, 0)
    assert clocks.parse_line("1500, 0x0000000000000004") == (1500.0, 4)
    assert clocks.parse_line("[N/A], [N/A]") is None
    assert clocks.parse_line("clocks.current.sm [MHz], clocks_event_reasons.active") is None
    assert clocks.parse_line("") is None


def test_decode_reasons_names_every_bit_and_keeps_an_unknown_one():
    assert clocks.decode_reasons(0) == []
    assert clocks.decode_reasons(0x4 | 0x40) == ["sw_power_cap", "hw_thermal_slowdown"]
    assert clocks.decode_reasons(0x1000 | 0x1) == ["gpu_idle", "0x1000"]


def test_summarize_keeps_min_median_max_and_the_slowdown_reasons():
    s = clocks.summarize([(1980.0, 0), (1500.0, 0x4), (1290.0, 0x4 | 0x10)])
    assert (s["sm_mhz_min"], s["sm_mhz_median"], s["sm_mhz_max"]) == (1290.0, 1500.0, 1980.0)
    assert s["samples"] == 3
    assert s["event_reasons"] == ["sw_power_cap", "sync_boost"]
    assert s["slowdown"] == ["sw_power_cap"]


def test_summarize_without_samples_says_so():
    s = clocks.summarize([])
    assert s["samples"] == 0 and "error" in s


def _fake_smi(tmp_path, monkeypatch, body):
    exe = tmp_path / "nvidia-smi"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    clocks.SmClockSampler._fields.clear()


def test_the_sampler_reads_the_samples_of_a_polling_nvidia_smi(tmp_path, monkeypatch):
    # One-shot probe: one line. Polling (-lms=...): three lines, then wait to be stopped.
    _fake_smi(tmp_path, monkeypatch, 'case "$*" in *-lms=*) printf "1980, 0x0\\n1755, 0x4\\n1500, 0x4\\n"; '
                                     'exec sleep 30;; *) echo "1980, 0x0";; esac\n')
    sampler = clocks.SmClockSampler("GPU-a").start()
    import time
    for _ in range(100):
        if len(sampler.samples) == 3:
            break
        time.sleep(0.02)
    s = sampler.stop()
    assert s["source"] == "nvidia-smi" and s["samples"] == 3
    assert s["sm_mhz_median"] == 1755.0 and s["slowdown"] == ["sw_power_cap"]


def test_the_sampler_falls_back_to_the_old_field_name(tmp_path, monkeypatch):
    _fake_smi(tmp_path, monkeypatch, 'case "$*" in *clocks_event_reasons*) echo "Field is not valid" >&2; exit 2;; '
                                     '*-lms=*) echo "1410, 0x0"; exec sleep 30;; *) echo "1410, 0x0";; esac\n')
    sampler = clocks.SmClockSampler("GPU-a").start()
    assert clocks.SmClockSampler._fields[(str(tmp_path / "nvidia-smi"), "GPU-a")] == "clocks_throttle_reasons.active"
    sampler.stop()


def test_the_sampler_reports_why_it_read_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    clocks.SmClockSampler._fields.clear()
    s = clocks.SmClockSampler("GPU-a").start().stop()
    assert s["source"] is None and s["error"] == "nvidia-smi is not on PATH"
    assert clocks.SmClockSampler(None).start().stop()["error"] == "nvidia-smi is not on PATH"


class ClockDevice(FakeDevice):
    def __init__(self):
        self.started = self.stopped = 0

    def clock_sampler(self, accelerator):
        device = self

        class Sampler:
            def start(self):
                device.started += 1
                return self

            def stop(self):
                device.stopped += 1
                return {"source": "fake", "sm_mhz_median": 1500.0}

        return Sampler()


def _run(monkeypatch, **overrides):
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved)
    impl = FakeImpl("plain", FakeAutotuner(), False)
    opts = make_opts(mode="bench", record_mode="bench", **overrides)
    writer, device = runner.Writer(stdout=False), ClockDevice()
    runner.run_case(make_ctx(opts), opts, writer, [impl], SimpleNamespace(shape=SHAPE, dist="normal"),
                    {"requested": "nk"}, "normal", SHAPE, device)
    (rec,) = [r for r in writer.records if r["impl"] == "plain"]
    return rec, device


def test_a_record_keeps_the_clock_of_its_case(monkeypatch):
    rec, device = _run(monkeypatch, clock_samples=True)
    assert rec["timing"]["sm_clock"] == {"source": "fake", "sm_mhz_median": 1500.0}
    assert (device.started, device.stopped) == (1, 1)


def test_no_sampling_when_turned_off_or_under_a_profiler(monkeypatch):
    for overrides in ({"clock_samples": False}, {"clock_samples": True, "profile_capture": True}):
        rec, device = _run(monkeypatch, **overrides)
        assert rec["timing"]["sm_clock"] is None and device.started == 0


def test_the_sampler_is_stopped_when_the_rounds_raise(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner.timing, "interleaved", boom)
    impl = FakeImpl("plain", FakeAutotuner(), False)
    opts = make_opts(mode="bench", record_mode="bench", clock_samples=True)
    device = ClockDevice()
    try:
        runner.run_case(make_ctx(opts), opts, runner.Writer(stdout=False), [impl],
                        SimpleNamespace(shape=SHAPE, dist="normal"), {"requested": "nk"}, "normal", SHAPE, device)
    except RuntimeError:
        pass
    assert device.stopped == 1


def _with_clock(rec, median, slowdown=(), top=1980.0):
    # compare.clock_below_max reads the maximum SM clock from
    # clock_policy.limits, a common field, never accelerator.details
    # (review finding 18) -- the same shape runner.Context.__init__ writes
    # via backend.clock_policy(accelerator) (kernel_bench/backend.py's
    # default_clock_policy, or a backend's own override such as
    # backends.cuda.clock_policy).
    rec["clock_policy"]["limits"] = list(rec["clock_policy"].get("limits") or []) + [
        {"name": "clocks_max_sm_mhz", "value": top, "unit": "MHz"}]
    rec["timing"]["sm_clock"] = {"source": "nvidia-smi", "sm_mhz_median": median, "slowdown": list(slowdown)}
    return rec


def test_compare_warns_once_per_device_about_cases_timed_below_the_maximum_clock():
    recs = [_with_clock(make_record("cublas", [1.0, 1.1, 0.9]), 1500.0, ["sw_power_cap"]),
            _with_clock(make_record("triton", [1.2, 1.3, 1.1]), 1500.0, ["sw_power_cap"])]
    warnings = [w for w in compare.summarize(recs)["warnings"] if "SM clock" in w]
    assert len(warnings) == 1
    assert "1 case(s)" in warnings[0] and "1500 MHz of 1980 MHz" in warnings[0] and "sw_power_cap" in warnings[0]


def test_compare_is_quiet_at_full_clock_or_without_samples():
    full = [_with_clock(make_record("cublas", [1.0, 1.1, 0.9]), 1980.0),
            _with_clock(make_record("triton", [1.2, 1.3, 1.1]), 1900.0)]
    bare = [make_record("cublas", [1.0, 1.1, 0.9]), make_record("triton", [1.2, 1.3, 1.1])]
    for recs in (full, bare):
        assert not [w for w in compare.summarize(recs)["warnings"] if "SM clock" in w]


def test_compare_counts_a_low_median_without_a_reason():
    recs = [_with_clock(make_record("cublas", [1.0, 1.1, 0.9]), 1290.0)]
    (w,) = [w for w in compare.summarize(recs)["warnings"] if "SM clock" in w]
    assert "1290 MHz" in w and "slowdown reasons" not in w


def _with_distribution(rec, seed):
    # Same shape, impl and unit (interleave_group_id), a different input
    # distribution -- so a different case_id, though every one of these
    # fixtures shares the default run_id/replica/uuid from make_record.
    rec = dict(rec)
    rec["input"] = dict(rec["input"], seed=seed)
    rec["case_id"] = record.compute_case_id(rec["op"], rec["shape"], rec["dtype"], rec["layout"], rec["input"])
    return rec


def test_compare_counts_cases_by_case_id_not_the_deleted_case_key():
    # Counting by op/shape/dtype/layout alone, without the input
    # distribution, would undercount three distributions of one shape,
    # all throttled, in one unit as "1 case(s)" -- rec["case_id"]
    # (which does hash the input) must report 3.
    recs = [_with_clock(_with_distribution(make_record("cublas", [1.0, 1.1, 0.9]), seed), 1290.0)
            for seed in (0, 1, 2)]
    (w,) = [w for w in compare.summarize(recs)["warnings"] if "SM clock" in w]
    assert "3 case(s)" in w
    assert f"replica {recs[0]['replica']}" in w
