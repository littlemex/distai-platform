"""CPU-only unit tests for accelbench_attribution.summary (a
human-readable view of one attribute() result)."""

from accelbench_attribution.summary import render_cpu_summary, render_nsys_summary, render_summary


def _nsys_data():
    return {
        "per_interval": [{
            "pid": 1, "step": 3, "phase": "forward", "wall_time_ms": 10.0, "executions": 2,
            "kernel_time_ms": 6.0, "copy_time_ms": 0.0, "device_ops": 2,
            "non_kernel_gap_per_execution_ms": 2.0,
            "top_kernels": [
                {"name": "bigKernel", "kind": "kernel", "count": 1, "time_ms": 4.0,
                 "aten_op": "aten::mm", "aten_shapes": [[128, 256], [256, 512]],
                 "case_suggestion": {"op": "gemm", "shapes": "128x512x256", "dtype": "bf16", "layout": None}},
                {"name": "smallKernel", "kind": "kernel", "count": 1, "time_ms": 2.0,
                 "aten_op": None, "aten_shapes": None, "case_suggestion": None},
            ],
        }],
        "unattributed": {"device_ops": 1, "kernel_time_ms": 0.5, "copy_time_ms": 0.0, "top_kernels": []},
    }


def test_render_nsys_summary_includes_per_interval_fields_and_top_kernels():
    text = render_nsys_summary(_nsys_data())
    assert "step 3 / phase forward" in text
    assert "wall=10.000ms" in text
    assert "kernel=6.000ms" in text
    assert "non_kernel_gap_per_execution=2.000ms" in text
    assert "calls=2" in text
    assert "bigKernel" in text and "aten_op=aten::mm" in text
    assert "smallKernel" in text


def test_render_nsys_summary_prints_a_ready_to_run_kernel_bench_command():
    text = render_nsys_summary(_nsys_data())
    assert "python -m kernel_bench bench --op gemm --shapes 128x512x256 --dtype bf16" in text


def test_render_nsys_summary_picks_the_highest_time_case_suggestion_across_intervals():
    data = _nsys_data()
    data["per_interval"].append({
        "pid": 1, "step": 4, "phase": None, "wall_time_ms": 5.0, "executions": 1,
        "kernel_time_ms": 5.0, "copy_time_ms": 0.0, "device_ops": 1,
        "non_kernel_gap_per_execution_ms": 0.0,
        "top_kernels": [
            {"name": "hugeKernel", "kind": "kernel", "count": 1, "time_ms": 99.0,
             "aten_op": "aten::addmm", "aten_shapes": [[8, 256], [8, 128], [128, 256]],
             "case_suggestion": {"op": "gemm", "shapes": "8x256x128", "dtype": None,
                                  "layout": None, "observed_dtype": "fp8"}},
        ],
    })
    text = render_nsys_summary(data)
    assert "hugeKernel" in text.split("Try the highest-time")[1]
    assert "python -m kernel_bench bench --op gemm --shapes 8x256x128" in text
    assert "--dtype" not in text.split("Try the highest-time")[1].split("\n")[1]
    assert "dtype is not known with confidence" in text
    assert "'fp8'" in text


def test_render_nsys_summary_reports_unattributed_device_ops():
    text = render_nsys_summary(_nsys_data())
    assert "unattributed: 1 device ops" in text


def test_render_nsys_summary_without_any_case_suggestion_still_renders():
    data = _nsys_data()
    data["per_interval"][0]["top_kernels"][0]["case_suggestion"] = None
    text = render_nsys_summary(data)
    assert "No kernel in this capture mapped onto a kernel_bench case" in text


def test_render_nsys_summary_reports_the_unavailable_reason_instead_of_the_generic_fallback():
    # A real capture: every real
    # _vllm_fa2_C::varlen_fwd call has aten_op/aten_shapes but no
    # case_suggestion, only a case_suggestion_unavailable reason -- the
    # generic "re-run with --pytorch=autograd-shapes-nvtx" fallback would
    # be actively misleading here, since shapes data already exists and
    # the gap is structural (a paged KV cache), not missing instrumentation.
    data = _nsys_data()
    data["per_interval"][0]["top_kernels"][0]["case_suggestion"] = None
    data["per_interval"][0]["top_kernels"][0]["case_suggestion_unavailable"] = (
        "_vllm_fa2_C::varlen_fwd's key/value are vLLM's paged KV-cache buffer, "
        "not a per-call tensor: total_q=512, h=14, d=64, b=256 sequences "
        "(from cu_seqlens_q).")
    data["per_interval"][0]["top_kernels"][0]["name"] = "flash::flash_fwd_splitkv_kernel"
    text = render_nsys_summary(data)
    assert "No kernel_bench case could be suggested for the highest-time recognized op " \
           "(flash::flash_fwd_splitkv_kernel):" in text
    assert "total_q=512, h=14, d=64, b=256 sequences" in text
    assert "re-run `nsys profile`" not in text  # the generic fallback must not also print


def test_render_nsys_summary_prefers_a_real_case_suggestion_over_an_unavailable_reason():
    # A real case_suggestion anywhere in the capture, even a smaller one,
    # still wins over an unavailable reason on a bigger kernel: "best" is
    # only ever a reportable case, never a fallback message.
    data = _nsys_data()
    data["per_interval"][0]["top_kernels"][1]["time_ms"] = 999.0
    data["per_interval"][0]["top_kernels"][1]["aten_op"] = "_vllm_fa2_C::varlen_fwd"
    data["per_interval"][0]["top_kernels"][1]["case_suggestion_unavailable"] = "some reason"
    text = render_nsys_summary(data)
    assert "python -m kernel_bench bench --op gemm --shapes 128x512x256 --dtype bf16" in text
    assert "No kernel_bench case could be suggested" not in text


def test_render_nsys_summary_finds_a_case_suggestion_outside_the_printed_top_rows():
    # A derived file keeps up to 10 top_kernels per interval, but only the
    # first TOP_ROWS (5) are printed; the highest-time case_suggestion
    # must still be found and used even when it sits at a lower rank than
    # what gets printed.
    data = _nsys_data()
    top_kernels = [
        {"name": f"kernel{i}", "kind": "kernel", "count": 1, "time_ms": 10.0 - i,
         "aten_op": None, "aten_shapes": None, "case_suggestion": None}
        for i in range(10)
    ]
    top_kernels[5]["case_suggestion"] = {
        "op": "gemm", "shapes": "64x64x64", "dtype": "bf16", "layout": None}
    data["per_interval"][0]["top_kernels"] = top_kernels
    text = render_nsys_summary(data)
    assert "kernel5" not in text.split("\n\n")[1]  # rank 6 is not among the printed lines
    assert "python -m kernel_bench bench --op gemm --shapes 64x64x64 --dtype bf16" in text


def test_render_cpu_summary_perf():
    data = {"source": "perf", "per_interval": [
        {"step": 1, "phase": None, "samples": 10, "sampled_ms": 2.5,
         "top_frames": [{"frame": "mine", "count": 7, "share": 0.7}]}],
        "unattributed": {"samples": 0, "sampled_ms": 0.0, "top_frames": []},
        "mean_sample_interval_ms": 0.25}
    text = render_cpu_summary(data)
    assert "perf-step-attribution summary" in text
    assert "samples=10" in text
    assert "2.500ms" in text
    assert "7 samples (70.0%) mine" in text


def test_render_cpu_summary_perf_reports_unknown_sampled_ms_rather_than_zero():
    # render_cpu_summary's own rendering of a perf row whose sampled_ms
    # is None (attribute_perf itself no longer produces this -- every
    # kept sample's own period makes sampled_ms a real number even with
    # only one sample -- but this is still a defensive rendering path
    # for a None value, not a misleading 0.0).
    data = {"source": "perf", "per_interval": [
        {"step": 1, "phase": None, "samples": 1, "sampled_ms": None,
         "top_frames": [{"frame": "mine", "count": 1, "share": 1.0}]}],
        "unattributed": {"samples": 0, "sampled_ms": None, "top_frames": []},
        "mean_sample_interval_ms": None}
    text = render_cpu_summary(data)
    assert "~unknown" in text


def test_render_cpu_summary_pyspy():
    data = {"source": "pyspy", "per_interval": [
        {"step": 1, "phase": "forward", "sampled_ms": 12.5,
         "top_frames_leaf": [{"frame": "wait", "time_ms": 10.0, "share": 0.8}],
         "top_frames_inclusive": []}],
        "unattributed": {"sampled_ms": 0.0, "top_frames_inclusive": [], "top_frames_leaf": []}}
    text = render_cpu_summary(data)
    assert "pyspy-step-attribution summary" in text
    assert "sampled=12.500ms" in text
    assert "10.000ms (80.0%) wait" in text


def test_render_summary_dispatches_on_source_key():
    assert "nsys-step-attribution" in render_summary(_nsys_data())
    assert "perf-step-attribution" in render_summary(
        {"source": "perf", "per_interval": [], "unattributed": {"samples": 0, "top_frames": []}})
