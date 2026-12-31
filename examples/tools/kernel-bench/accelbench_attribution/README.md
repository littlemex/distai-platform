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

### Capturing a kernel's own PyTorch op and input shapes

CUPTI's own kernel table has grid/block dimensions, not a GEMM's `M`/`N`/`K`
or an attention call's `B`/`H`/`S`/`D` (RESULTS.md "Step 4": the real e2e
run could not turn its own top kernel into a `kernel_bench bench` case for
exactly this reason). `nsys profile --pytorch=autograd-shapes-nvtx` adds
that: per the Nsight Systems User Guide's
["PyTorch Profiling"](https://archive.docs.nvidia.com/nsight-systems/2025.6/UserGuide/index.html#pytorch-profiling)
section (the version-pinned archive of 2025.6.3, the exact release this
directory's `Dockerfile` pins), it is
`torch.autograd.profiler.emit_nvtx(record_shapes=True)` turned on from the
`nsys profile` command line instead of a code change, which pushes one NVTX
range per ATen op (`aten::mm`, `aten::addmm`, ...) with its input shapes in
the range's own text. (The same option also lists
`--pytorch=functions-trace-shapes`: a different, higher-level mechanism --
annotating `forward`/`backward`/`step` operations, not individual ATen
calls -- that this extractor does not read.)

```bash
nsys profile -t cuda,nvtx --pytorch=autograd-shapes-nvtx \
    -o profile.nsys-rep -- python train.py
```

With that flag, `nsys-step-attribution`'s `top_kernels` rows gain
`aten_op`/`aten_shapes` (the narrowest enclosing ATen range on the same
thread that launched the kernel, through the same correlation ID this
extractor already uses for step/phase attribution) and, when the op is one
`kernel_bench` has (`gemm`: `aten::mm`/`addmm`/`matmul`/`linear`, 2D only;
`attention`: `aten::scaled_dot_product_attention`'s own padded
`[B, H, S, D]` shape, or vLLM's own `_vllm_fa2_C::varlen_fwd` custom kernel
and its packed, batch-less one -- `nsys_attribution.py`'s `_ATEN_OP_KINDS`
is the one place this mapping is kept), a `case_suggestion`
(`{"op", "shapes", "dtype", "layout"}`) ready to paste into
`python -m kernel_bench bench --op ... --shapes ... --dtype ...`.
`case_suggestion["dtype"]` is a best-effort read of the *kernel's own name*
(for example `..._bf16_s16816gemm...`), not the PyTorch tensor's real dtype
(the `emit_nvtx` text above does not carry one) -- `None` when the kernel's
name does not plainly say `bf16`/`fp16` (`kernel_bench`'s own `--dtype`
choices), with whatever token it did find under `observed_dtype` instead of
being forced into one of those two. `case_suggestion["layout"]` is always
`None`: nothing read here establishes `kernel_bench`'s own `--layout`
(which memory layout the B matrix has) with any confidence, and a wrong
layout guess is worse than none; see `nsys_attribution.py`'s
`_case_suggestion` docstring and REPORT.md.

Confirmed against a real capture (round 2's e2e run, issue #180,
`e2e/RESULTS2.md`): PyTorch 2.14.0's real `emit_nvtx(record_shapes=True)`
text is `"<op>[, seq = N], op_id = N, sizes = <shapes>, input_op_ids =
<list>"` -- an `op_id` field always sits between the op name and `sizes`,
and a trailing `input_op_ids` field always follows `sizes`, neither of
which the original, PROVISIONAL `"<op>[, seq = N][, sizes = <shapes>]"`
reading accounted for. `_parse_aten_text` now strips the scalar fields by
regex and finds `sizes`/`input_op_ids` by bracket-depth matching rather
than a fixed-order one, so the three can appear in any combination;
`tests/unit/test_nsys_attribution.py`'s
`test_parse_aten_text_of_the_real_capture_text_quoted_in_results2` uses
RESULTS2.md's own real text verbatim. A real vLLM attention kernel
(`_vllm_fa2_C::varlen_fwd`, round 2's own capture's single largest kernel
by total device time) is mapped onto `kernel_bench`'s `attention` op too,
reading its own packed `[total_tokens, num_heads, head_dim]` shape as one
packed sequence (`b=1`) rather than guessing where `cu_seqlens_q`/
`cu_seqlens_k` sit in the call's own argument list -- see
`_case_suggestion`'s own comment for why. The repository has no literal
captured sample of this op's own `emit_nvtx` text yet (only RESULTS2.md's
prose description of the op's name and its real argument order from
Dao-AILab/flash-attention's public `mha_varlen_fwd`); the next GPU run
should save one to `tests/unit/fixtures/`, the same way this round's
`real-train.sqlite.sql` replaced a hand-written nsys fixture.

### Known issue: capturing shapes under vLLM needs `--enforce-eager`

Round 2's e2e run (`e2e/RESULTS2.md`, `e2e/round2/fixtures/README.md`)
found that vLLM's default, `torch.compile`-based engine crashes at engine
start (`EngineCoreProc.profile_run`/`_dummy_run`) under `nsys profile
--pytorch=autograd-shapes-nvtx`:

```text
torch.fx.experimental.symbolic_shapes.ConstraintViolationError: Constraints violated
(L['input_ids'].size()[0], L['positions'].size()[0])! ... You marked
L['input_ids'].size()[0] as dynamic but your code specialized it to be a
constant (2048)
```

on vllm 0.34.0 / torch 2.14.0+cu130: `torch.autograd.profiler.emit_nvtx
(record_shapes=True)` (what `--pytorch=autograd-shapes-nvtx` turns on)
conflicts with Dynamo's dynamic-shape guard building. Passing
`--enforce-eager` to `vllm serve` (skipping `torch.compile` entirely) lets
the capture run; this is an interaction between vLLM, PyTorch Dynamo and
Nsight Systems' own PyTorch profiling hook at these versions, not a defect
in this repository's code, and future vLLM/PyTorch/nsys releases may no
longer need it.

## `cpu-step-attribution`

Joins `perf script` output (recorded with `perf record -k
CLOCK_MONOTONIC`, the same clock the step file uses) and `py-spy record
--format chrometrace` output (converted from its own capture-relative
clock through a sidecar file, read from `--pyspy-sidecar`) to one rank's
step file by time, and reports the top CPU frames by sample count and
share, per step and phase.

Both profilers attach to the *same* training process (review's second
round, finding 12: an earlier version of this example launched `python
train.py` twice, once under each profiler -- two unrelated runs, not one
run seen through two tools) and `perf script` is read with
`-F comm,pid,tid,time,event,ip,sym,dso` (review's second round, finding
3: without an explicit `-F`, `perf script`'s own default columns give a
TID but no PID, so this extractor's `--pid` filter cannot tell this
process's samples from another one's on the same host, and
`unfiltered_samples` in the derived output -- see `cpu_attribution.
attribute_perf`'s own docstring -- would be every sample instead of zero;
`-g` on `perf record` is unrelated to this and optional -- call chains or
not, the leading sample line is parsed the same way either way):

```bash
python train.py &
train_pid=$!
perf record -k CLOCK_MONOTONIC -g -p "$train_pid" -o perf.data &
perf_pid=$!
py-spy record --pid "$train_pid" --format chrometrace -o pyspy.json &
pyspy_pid=$!
wait "$train_pid"
kill "$perf_pid" 2>/dev/null; wait "$perf_pid" 2>/dev/null
wait "$pyspy_pid"
perf script -i perf.data -F comm,pid,tid,time,event,ip,sym,dso > perf.script.txt
python -m accelbench_attribution attribute --extractor cpu \
    --run-id "$ACCELBENCH_RUN_ID" --replica 0 --attempt "$ACCELBENCH_ATTEMPT" \
    --out-dir /path/to/run/directory \
    --steps "artifacts/0-$ACCELBENCH_ATTEMPT/steps-rank0.jsonl" \
    --perf perf.script.txt --pyspy pyspy.json --pyspy-sidecar pyspy.sidecar.json
```

`--attempt` is not optional here the way `--replica 0` is (review's
second round, finding 12): `accelbench_step` defaults an unset
`ACCELBENCH_ATTEMPT` to a random id, not the literal `"0"` (review
finding 9), so passing a literal `--attempt 0` on this command line when
the step file was written under that random default would read the
*wrong* rank's step file's own directory, or none at all -- give it the
same `$ACCELBENCH_ATTEMPT` the training process itself ran under; the CLI
also now checks this attempt (and `--run-id`/`--replica`) against the
step file's own first line and refuses on a mismatch, rather than
pairing a profile with the wrong rank's steps silently.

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
writes `derived/<replica>-<attempt>/<n>/<extractor>-<extractor_version>.json`
under `--out-dir` (`kernel_bench.ids.derived_path`, review finding 16),
picking the next unused `<n>` unless `--n` is given, and prints the path
it wrote.

## Known issues

| Issue | What happens | What to do |
| --- | --- | --- |
| CUDA graph replay attribution is not checked on real hardware | `nsys-step-attribution` assumes CUPTI attributes a graph-replayed kernel's own `correlationId` to the specific replay's own launch call (`cudaGraphLaunch`), not to the capture-time launch; this issue ran no `nsys` capture of a CUDA-graph-using workload (no GPU run, see REPORT.md's GPU plan) | Verify against a real capture of a workload that uses CUDA graphs (for example vLLM's `enforce_eager=False`) before relying on this for such a workload; a kernel whose graph replay is *not* attributed this way would show up as `unattributed` with a non-trivial `kernel_time_ms`, which is itself a visible signal that this assumption needs revisiting |
| `--pyspy-sidecar` has no writer in this repository yet | Nothing under `examples/` launches `py-spy` next to a profiled workload | A later change (RFC #169 section 13 step 10, cluster glue) writes it when `py-spy` is launched |
| The NVTX payload fallback (`nvtx_compat.py`) is read by name-parsing a message string | When the installed `nvtx` binding's `annotate()` has no `payload=` keyword, the step number is read back from text instead of the `int64Value` column | Install an `nvtx` release whose `annotate()` accepts `payload=`; `_step_number` in `nsys_attribution.py` falls back automatically either way |
