# accelbench_attribution

The two attribution extractors of [RFC #169](https://github.com/littlemex/distai-platform/issues/169)
section 14: the second half of the workload loop, after
[`accelbench_step`](../accelbench_step/README.md) has produced a step file
and the workload was profiled -- turning "this step was slow" into "these
kernels (GPU) and these CPU functions, in this step and phase". Once a
specific kernel is found this way, [`../README.md`](../README.md) (the
`bench`/`tune`/`profile` harness) measures and improves it in isolation.

Both extractors are CPU-only: they read a profiler's own output file
after the fact and need no cluster, no GPU and no AWS credentials to run
(only to have produced their input in the first place).

## `nsys-step-attribution`

Reads a Nsight Systems SQLite export (`nsys export --type sqlite`) and
attributes each GPU kernel (and memcpy/memset, when present) to the step
and phase interval of the CPU thread that launched it, through the launch
API's correlation ID -- never by GPU time overlap (RFC #169 section 8).
The step and phase intervals come from this *same* capture's NVTX events
(the ranges `accelbench_step` opened), not from the step file, so no
clock conversion is needed on the GPU side; see the module docstring of
[`nsys_attribution.py`](nsys_attribution.py) for the full reasoning and
the exact SQLite tables and columns read, with their citation.

```bash
nsys profile -t cuda,nvtx -o profile.nsys-rep -- python train.py
nsys export --type sqlite -o profile.sqlite profile.nsys-rep
python -m accelbench_attribution attribute --extractor nsys \
    --run-id "$ACCELBENCH_RUN_ID" --replica 0 --attempt 0 \
    --out-dir /path/to/run/directory --sqlite profile.sqlite --report profile.nsys-rep
```

NVTX tracing (`-t cuda,nvtx` or the Nsight Systems GUI's NVTX option) must
be on: without it, the capture has no `accelbench.step`/
`accelbench.phase.*` ranges, and this extractor refuses with a specific
error instead of reporting every kernel as unattributed.

## `cpu-step-attribution`

Joins `perf script` output (recorded with `perf record -k
CLOCK_MONOTONIC`, the same clock the step file uses) and `py-spy record
--format chrometrace` output (converted from its own capture-relative
clock through a sidecar file, read from `--pyspy-sidecar`) to one rank's
step file by time, and reports the top CPU frames by sample count and
share, per step and phase.

```bash
perf record -k CLOCK_MONOTONIC -g -o perf.data -- python train.py
perf script -i perf.data > perf.script.txt
py-spy record --format chrometrace -o pyspy.json -- python train.py
python -m accelbench_attribution attribute --extractor cpu \
    --run-id "$ACCELBENCH_RUN_ID" --replica 0 --attempt 0 \
    --out-dir /path/to/run/directory \
    --steps artifacts/0-0/steps-rank0.jsonl \
    --perf perf.script.txt --pyspy pyspy.json --pyspy-sidecar pyspy.sidecar.json
```

Only formats that keep per-sample times are accepted. An aggregated `perf
report` summary, a folded/flamegraph stack text, or a non-chrometrace
`py-spy` JSON (for example speedscope) is refused with a specific error
naming what was expected instead -- "an aggregated flame graph cannot be
split by step" (RFC #169 section 14).

### The `--pyspy-sidecar` file

PROVISIONAL (see REPORT.md): cluster glue, not part of this change, would
write this file when it launches `py-spy` next to a profiled workload.
Its shape, read by `cpu_attribution.read_pyspy_sidecar`:

```json
{
  "schema": "accelbench/pyspy-sidecar/v1alpha1",
  "capture_start_CLOCK_MONOTONIC_ns": 123456789012345,
  "uncertainty_ns": 500000
}
```

`capture_start_CLOCK_MONOTONIC_ns` is a `CLOCK_MONOTONIC` reading, on the
same host and in the same clock domain as the step file, taken as close
as possible to when `py-spy` started recording; `uncertainty_ns` is how
far that reading could be from the true capture start (RFC #169 section
14: "a sidecar records the capture start on the clock used by the step
files, with its uncertainty"). Without one, a marker function visible in
the profile is the RFC's documented alternative, not implemented here.

## CLI (PROVISIONAL)

`python -m accelbench_attribution attribute --extractor {nsys,cpu} ...`
is this issue's own choice of entry point name, not fixed by RFC #169
section 14 itself (which only asks for "a CLI entry point for both
extractors"); see `__main__.py`'s module docstring and REPORT.md. It
writes `derived/<replica>-<attempt>/<n>.<extractor>.json` under
`--out-dir` (CONTRACT.md #4), picking the next unused `<n>` unless `--n`
is given, and prints the path it wrote.

## Known issues

| Issue | What happens | What to do |
| --- | --- | --- |
| CUDA graph replay attribution is not checked on real hardware | `nsys-step-attribution` assumes CUPTI attributes a graph-replayed kernel's own `correlationId` to the specific replay's own launch call (`cudaGraphLaunch`), not to the capture-time launch; this issue ran no `nsys` capture of a CUDA-graph-using workload (no GPU run, see REPORT.md's GPU plan) | Verify against a real capture of a workload that uses CUDA graphs (for example vLLM's `enforce_eager=False`) before relying on this for such a workload; a kernel whose graph replay is *not* attributed this way would show up as `unattributed` with a non-trivial `kernel_time_ms`, which is itself a visible signal that this assumption needs revisiting |
| `--pyspy-sidecar` has no writer in this repository yet | Nothing under `examples/` launches `py-spy` next to a profiled workload | A later change (RFC #169 section 13 step 10, cluster glue) writes it when `py-spy` is launched |
| The NVTX payload fallback (`nvtx_compat.py`) is read by name-parsing a message string | When the installed `nvtx` binding's `annotate()` has no `payload=` keyword, the step number is read back from text instead of the `int64Value` column | Install an `nvtx` release whose `annotate()` accepts `payload=`; `_step_number` in `nsys_attribution.py` falls back automatically either way |
