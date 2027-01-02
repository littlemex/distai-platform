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
(only to have produced their input in the first place). This package is
separate from `kernel_bench/`, but imports `kernel_bench.ids` (for ids and
derived-file paths) and `accelbench_step.nvtx_names` (so the two packages
can never disagree on a domain name) -- copy both alongside it, or install
this whole `kernel-bench` directory, rather than copying only
`accelbench_attribution/` on its own.

## Prerequisites

```bash
cd examples/tools/kernel-bench
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
```

Tool versions checked, and what each one needs to run:

| Tool | Version checked | Install | Permission needed |
| --- | --- | --- | --- |
| `nsys` (Nsight Systems) | 2025.6.3.541 | part of the CUDA toolkit, or [NVIDIA's own download](https://developer.nvidia.com/nsight-systems) | none beyond normal GPU access |
| PyTorch | 2.14.0+cu130 | `pip install torch==2.14.0` (or your image's pin) | -- |
| vLLM | 0.34.0 | `pip install vllm==0.34.0` | -- |
| `perf` | 6.8.12 | distro package (for example `linux-tools-$(uname -r)` on Ubuntu); the distro wrapper script can refuse to run when the container image's `linux-tools` package does not match the *host* kernel version -- if so, find and call the real `perf` binary directly (commonly under `/usr/lib/linux-tools/<kernel-version>/perf`) | reading another process's events needs `CAP_SYS_PTRACE`/`CAP_SYS_ADMIN` (or root), and the kernel's `kernel.perf_event_paranoid` sysctl must allow it (`-1` is the most permissive; `2`, the common distro default, blocks per-process sampling) |
| `py-spy` | 0.4.4 | `pip install py-spy==0.4.4` | `py-spy record --pid <other process>` needs the same ptrace access as `perf` above; on a kernel with Yama's `ptrace_scope` hardening (`/proc/sys/kernel/yama/ptrace_scope` > 0), run it as root or alongside `CAP_SYS_PTRACE` |

A Kubernetes Pod needs both capabilities explicitly granted (a
`restricted` Pod Security Standard denies them by default); see your
cluster's Pod spec for how to add `SYS_PTRACE`/`SYS_ADMIN`.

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
cd examples/tools/kernel-bench
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export ACCELBENCH_RUN_ID=run1 ACCELBENCH_RUN_KIND=workload ACCELBENCH_ATTEMPT=a1

nsys profile -t cuda,nvtx -o profile.nsys-rep -- python train.py
nsys export --type sqlite -o profile.sqlite profile.nsys-rep
python -m accelbench_attribution attribute --extractor nsys \
    --run-id "$ACCELBENCH_RUN_ID" --attempt "$ACCELBENCH_ATTEMPT" \
    --out-dir /path/to/run/directory --sqlite profile.sqlite --report profile.nsys-rep
```

`--replica` defaults to `0` for this extractor (there is no step file to
read it from); give it explicitly (`--replica "$ACCELBENCH_REPLICA"`) when
the training process itself ran with a non-default `ACCELBENCH_REPLICA`.
`--attempt` has no such default -- it must match whatever
`ACCELBENCH_ATTEMPT` the training process ran under (see
[`../accelbench_step/README.md`](../accelbench_step/README.md#what-it-does-not-do)
for why that is not the literal `"0"` by default). A wrong `--attempt`
does not make this command read the wrong run's step/phase information
-- that always comes from the capture's own NVTX events, regardless of
`--attempt` -- it only mislabels the derived file's own output path and
`record_id` as belonging to the wrong attempt.

NVTX tracing (`-t cuda,nvtx` or the Nsight Systems GUI's NVTX option) must
be on: without it, the capture has no `accelbench.step`/
`accelbench.phase.*` ranges, and this extractor refuses with a specific
error instead of reporting every kernel as unattributed.

A phase's own explicit step number (set by `phase(step_n=...)`, or read
from its enclosing `with step(...):`, on the `accelbench_step` side)
takes precedence over time overlap when the two disagree: a phase
tagged with step 5 is still attributed to step 5 even once that phase
outlives step 5's own NVTX range, and still gets its own `per_interval`
row with zero `wall_time_ms` if it never overlaps step 5's range at all,
rather than being matched to whichever different step happens to be
open at the time. A phase recorded with `step: null` has no explicit tag
to take precedence, so it matches purely on time overlap: it is
attributed to whichever step's own range contains its launch's
timestamp, the same as an untagged device op would be.

A device op ends up in `unattributed` (not in any `per_interval` row)
for any of several unrelated reasons, not only "no step was open": its
own CUDA runtime launch call has no `correlationId` at all; the capture
has no runtime row matching the `correlationId` it does have; its
process has no `accelbench.step`/`accelbench.phase.*` ranges in this
capture at all (reachable two ways: an *explicit* `--pid` drops every op
decoded to a *different* process outright, before it could ever reach
`unattributed` this way -- see "Scoping one `nsys` capture..." below --
but a single-process capture needing no `--pid` at all does not drop
another, uninstrumented process's ops the same way: with no `--pid`
given, they are not excluded up front, so they fall through to this
same `unattributed` bucket instead, for the same underlying reason --
no `accelbench.step`/`accelbench.phase.*` ranges of their own to be
attributed against); or -- the time-based case --
its own launch timestamp falls outside every `accelbench.step` range of
its own process (a phase
being open at that instant is not enough on its own; only whether a
*step* range contains it decides this, independent of whether any
phase also covers that instant). A launch inside a phase that is
explicitly tagged to a step which has, by that point, already ended is
*not* automatically `unattributed`: if a different step is open at that
instant, the launch is attributed to that step's own whole-step row
(with no phase), the phase's own step tag deciding only which phase
matches, never which step does. The launch is `unattributed` for this
reason only when no step interval at all covers that instant -- the
same time-based case above -- regardless of whether the tagged phase's
own NVTX range is still open.

`per_interval` rows are inclusive at every nesting level a launch falls
inside: a kernel counts toward its own innermost phase's row, toward
every phase enclosing it, and toward the whole-step (`phase: null`) row
of every step currently open around it -- an inner, nested `step(1)`'s
own kernel also counts toward its outer `step(0)`'s whole-step row,
since `step(0)`'s own `wall_time_ms` (built from its own NVTX range)
already spans that kernel's launch time. Summing
`kernel_time_ms`/`wall_time_ms`/`executions` (or any other field)
across rows at different nesting levels double- or triple-counts
that time; read each row on its own instead. An interval can have
`device_ops >= 1` while `executions` is `0` -- and `non_kernel_gap_per_execution_ms`
is then `null`, since that gap is per-execution and there were none --
when an untagged phase's own NVTX range opens *before* the step it ends
up overlapping: the row-seeding pass (keyed by each interval's own
start) never seeds a bucket for that phase, but a kernel launched once
the step has also opened is still attributed into it by the separate,
purely time-based device-op pass. `python -m accelbench_attribution
attribute`'s own human-readable summary renders that `null` gap as
`n/a (0 executions)` rather than raising; a caller reading the derived
file's JSON directly must handle a `null` there itself.

A row's `copy_time_ms` (memcpy/memset device time, kept out of
`kernel_time_ms` since it runs no kernel) is *not* subtracted from
`non_kernel_gap_per_execution_ms`: that gap is wall time minus
`kernel_time_ms` alone, so copy time stays inside the gap. Do not read
a non-trivial gap as pure idle/CPU-only time without also checking
`copy_time_ms` for that same row -- a busy copy engine can account for
some, or all, of it.

### Scoping one `nsys` capture shared by several processes to one of them

One `nsys profile` session can wrap several independent,
`accelbench_step`-instrumented processes at once (for example two
training ranks launched under one shared session). Every derived file
this command writes is named for exactly one `--replica`, so when the
capture has ranges for more than one process, `--pid <pid>` is required:
it scopes the derived file to one process alone -- its `per_interval`
rows, and its `unattributed` bucket, then hold only that process's own
data, never another process's kernels merged in. Omitting `--pid` on a
multi-process capture is refused, naming the process ids the capture
does have, for the same reason a `--pid` this capture has no accelbench
ranges for at all (a typo, or a process that was never part of this
capture) is refused: a derived file must only ever hold the process it
names, whether that mismatch comes from a wrong `--pid` or from no
`--pid` at all on a capture that cannot be resolved to one process on
its own. A capture with ranges for only one process needs no `--pid` --
there is only one process to pick, so a plain `nsys profile -- python
train.py` capturing one rank needs no change at all:

```bash
python -m accelbench_attribution attribute --extractor nsys \
    --run-id "$ACCELBENCH_RUN_ID" --replica 0 --attempt "$ACCELBENCH_ATTEMPT" \
    --out-dir /path/to/rank0/directory --sqlite shared.sqlite --report shared.nsys-rep --pid "$PID_RANK0"
python -m accelbench_attribution attribute --extractor nsys \
    --run-id "$ACCELBENCH_RUN_ID" --replica 1 --attempt "$ACCELBENCH_ATTEMPT" \
    --out-dir /path/to/rank1/directory --sqlite shared.sqlite --report shared.nsys-rep --pid "$PID_RANK1"
```

### Capturing a kernel's own PyTorch op and input shapes

CUPTI's own kernel table has grid/block dimensions, not a GEMM's `M`/`N`/`K`
or an attention call's `B`/`H`/`S`/`D`. `nsys profile
--pytorch=autograd-shapes-nvtx` adds that: per the Nsight Systems User
Guide's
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
`kernel_bench` has and the shape can actually be expressed as one of its
cases (`gemm`: `aten::mm`/`addmm`/`matmul`/`linear`, 2D only;
`attention`: `aten::scaled_dot_product_attention`'s own padded
`[B, H, S, D]` shape only -- `nsys_attribution.py`'s `_ATEN_OP_KINDS` is
the one place the op-name mapping is kept, `_case_suggestion` the one
place the shape-reading is), a `case_suggestion`
(`{"op", "shapes", "dtype", "layout"}`) ready to paste into
`python -m kernel_bench bench --op ... --shapes ... --dtype ...` (see "How
to read the derived file" below for the CLI that builds this command for
you automatically). `case_suggestion["dtype"]` is a best-effort read of the
*kernel's own name* (for example `..._bf16_s16816gemm...`), not the
PyTorch tensor's real dtype (the `emit_nvtx` text above does not carry
one) -- `None` when the kernel's name does not plainly say `bf16`/`fp16`
(`kernel_bench`'s own `--dtype` choices), with whatever token it did find
under `observed_dtype` instead of being forced into one of those two.
`case_suggestion["layout"]` is always `None`: nothing read here establishes
`kernel_bench`'s own `--layout` (which memory layout the B matrix has)
with any confidence, and a wrong layout guess is worse than none; see
`nsys_attribution.py`'s `_case_suggestion` docstring.

Confirmed against a real capture: PyTorch 2.14.0's real
`emit_nvtx(record_shapes=True)` text is `"<op>[, seq = N], op_id = N,
sizes = <shapes>, input_op_ids = <list>"` -- an `op_id` field always sits
between the op name and `sizes`, and a trailing `input_op_ids` field
always follows `sizes`. `_parse_aten_text` strips the scalar fields by
regex and finds `sizes`/`input_op_ids` by bracket-depth matching rather
than a fixed field order, so the three can appear in any combination; see
`tests/unit/test_nsys_attribution.py`'s
`test_parse_aten_text_of_a_real_emit_nvtx_capture` for the
real text this was checked against.

### Known issue (partially resolved, Issue #184): vLLM's own attention kernel's `case_suggestion`

`aten_op`/`aten_shapes` *are* reported correctly for a real vLLM attention
kernel (`_vllm_fa2_C::varlen_fwd`) -- its query is packed,
`[total_tokens, num_heads, head_dim]`, every sequence's tokens
concatenated along dim 0 -- but by shape alone, `case_suggestion` is
always `None` for it, with a `case_suggestion_unavailable` reason string
in its place (see "How to read the derived file" below for where that
reason shows up). This is confirmed against two real call shapes saved to
`tests/unit/fixtures/real-vllm-varlen-fwd.samples.json`, picked from a
real vLLM 0.34.0 serving capture with 168 distinct real call shapes
(`tests/unit/fixtures/README.md`), not a guess: the op's
key/value argument is not a per-call tensor at all, but vLLM's own paged
KV-cache buffer (`[num_blocks, block_size, 2, head_dim]`, one fixed-size
allocation shared by every call), and the real per-sequence context
length each call actually attends to lives in `block_table`'s and
`cu_seqlens_k`'s own *values* -- which `--pytorch=autograd-shapes-nvtx`'s
shapes-only capture never records. There is therefore no capture-derived
number this module could use for `kernel_bench`'s own dense `attention`
case, in either its uniform-length form (`--op attention --shapes
BxHxSxD`) or its explicit-query/key-value-length form (`--op attention
--shapes BxHxSQxSKVxD`): the real call packs between 1 and 256
independently-sized sequences into one batch, and neither form of
`kernel_bench`'s case has any way to express that at all, paged cache
or not. Batch size and head count/dimension are still read from
the call's own `cu_seqlens_q`/`q` shapes and reported in the reason text,
for a human to see what *was* knowable even without one.

Issue #184 added `kernel_bench`'s own `paged_attention` op (one
`num_sequences`, per-sequence query/KV lengths, a paged KV cache) for
exactly this shape, and a second, optional source of the missing
per-sequence lengths: `accelbench_step`'s own paged-attention hook
(`../accelbench_step/README.md`'s "The paged-attention per-step
histogram" section) reads them from the scheduler's own output --
values, never shapes -- and writes a per-step histogram to
`artifacts/<replica>-<attempt>/paged-attention-rank<rank>.jsonl`, next to
the regular step file. Pass every rank's own file to `attribute
--extractor nsys` with `--paged-attention-steps` (repeatable, one per
rank):

```bash
python -m accelbench_attribution attribute --extractor nsys \
    --run-id RUN --attempt ATTEMPT --out-dir RUN_DIR --sqlite profile.sqlite \
    --report profile.nsys-rep --paged-attention-steps paged-attention-rank0.jsonl
```

When a histogram matching this kernel's own `(pid, step)` is found (the
same real OS pid and step number every `case_suggestion_unavailable`
reason already names), `case_suggestion` holds a real `paged_attention`
suggestion instead of `None`, and `case_suggestion_unavailable` goes back
to `None` too. Unlike `gemm`/`attention`'s own `case_suggestion`, this one
has no `shapes` token to re-run with directly -- `paged_attention` has no
`--shapes AxBxCxD`-style inline form at all (a row's `q_lens`/`kv_lens`
have no short form) -- so the suggestion is a ready-to-paste suite row
under its own `suite_row` key, plus a `note` explaining two approximations
the histogram cannot avoid: `q_lens`/`kv_lens` are read back sorted
ascending, not the scheduler's real per-sequence pairing (a histogram is
`[[length, count], ...]`, which never carried that order to begin with --
though `kv_lens[i] >= q_lens[i]` at every index is still guaranteed, since
every *original* pair had that property before the histogram aggregated
it); and `kv_heads` is assumed equal to `q_heads` (no GQA), since the real
kernel's own KV-cache buffer shape never carries a `kv_heads` axis to read
it from. Paste `suite_row` into a suite file's `rows`
(`kernel_bench/schemas/suite-v1alpha1.json`) under a row ID of your own,
correcting `kv_heads` by hand when the real model's own value is known,
and run it with `--op paged_attention --shapes <that row's own id>`. No
matching histogram (no `--paged-attention-steps` given, or none of the
files given cover this kernel's own `(pid, step)`) keeps exactly the
previous behavior: `case_suggestion_unavailable`'s reason text names this
explicitly.

### Known issue: capturing shapes under vLLM needs `--enforce-eager`

vLLM's default, `torch.compile`-based engine crashes at engine start
(`EngineCoreProc.profile_run`/`_dummy_run`) under `nsys profile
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
longer need it. `--enforce-eager` also disables CUDA graphs, which changes
the performance being measured -- decide, before capturing, whether you
want "how fast is this engine in production" (graphs on; no shapes) or
"what op produced this kernel" (graphs off, via `--enforce-eager`; shapes
available) -- the two captures are not comparable to each other.

## `cpu-step-attribution`

Joins `perf script` output (recorded with a time-based event -- `perf
record -e task-clock` or `-e cpu-clock` -- and `-k CLOCK_MONOTONIC`, the
same clock the step file uses) and `py-spy record --format chrometrace`
output (converted from its own capture-relative clock through a sidecar
file, read from `--pyspy-sidecar`) to one rank's step file by time, and
reports the top CPU frames by sample count and share, per step and
phase.

Both profilers must attach to the *same* training process (launching
`python train.py` twice, once under each profiler, gives two unrelated
runs, not one run seen through two tools), and `perf script` must be read
with `-F comm,pid,tid,time,period,event,ip,sym,dso` explicitly -- without
it, `perf script`'s own default columns give a TID but no PID, so this
extractor's `--pid` filter cannot tell this process's samples from
another one's on the same host, and `unfiltered_samples` in the derived
output (see `cpu_attribution.attribute_perf`'s own docstring) would be
every sample instead of zero. (`-g` on `perf record` is unrelated to this
and optional -- call chains or not, the leading sample line is parsed the
same way either way.) A capture recorded with an event other than
`task-clock`/`cpu-clock` (for example `cycles`) is refused with a clear
error rather than silently read as if its own `period` were
nanoseconds: the `event` column named above is what this check reads,
so dropping it from `-F` would also drop this safety net.

`perf`'s own samples are discrete points with no duration of their own,
so each `per_interval` row (and the `unattributed` bucket) reports both a
raw `samples` count and a derived `sampled_ms`, summing each kept
sample's own `period` column (a time-based event's period is already in
nanoseconds, so `sampled_ms` is `sum(period_ns) / 1e6`). A per-thread
mean gap between that thread's own consecutive samples was tried first
and rejected: that measures a thread's *elapsed* span, not its CPU time,
and a multi-threaded process's own threads run concurrently, so their
spans overlap and summing them overcounts -- confirmed on real hardware,
where it produced a combined "CPU time" far larger than the capture's
own wall-clock duration times its CPU count allows. `perf script` input
recorded with a column list that drops `period` (or with a sampling
frequency and no period field at all) is refused with
`cpu_attribution.MissingSamplePeriodError` rather than silently
estimating a wrong number this way again, unless `--perf-frequency <hz>`
is given to derive a fixed period (`1 / frequency` seconds) to use for
every sample instead. `mean_sample_interval_ms` is still reported, for
visibility into the capture's own sampling density, but plays no part in
computing `sampled_ms` and is not `perf record`'s configured sampling rate
either, which `perf script` output never states on its own; it is `null`
when fewer than two samples survive filtering, since a single point, or
none, has no gap to measure any rate from (`sampled_ms` itself does not
depend on there being two samples -- one sample's own period is already
enough). `py-spy`'s own rows report `sampled_ms` directly (summed real
span durations, not an estimate); the field name is the same across both
sources so a caller does not need to branch on `source` just to read
"how much CPU time landed here" -- but see
`cpu_attribution.attribute_perf`'s own docstring for exactly how `perf`'s
own figure is computed versus `py-spy`'s measured one.

`py-spy` attribution merges a frame that recurses on its own call stack
into one span per thread instead of double-counting each level of
recursion, and qualifies a frame's name with its own file when the
capture reports one (two different functions named, say, `forward` in
two different modules are not merged into one row just because they
share a name). Time is summed across every thread an interval's own
samples came from, so `sampled_ms` on a row can exceed that interval's
own `wall_time_ms` when more than one thread was active inside it at
once. Time within half of `uncertainty_ns` (the `--pyspy-sidecar`'s own
clock uncertainty) of either side of a step/phase boundary a piece
actually crosses is credited to neither the step/phase before nor the
one after, but reported in the top-level `boundary_uncertain_inclusive_ms`/
`boundary_uncertain_leaf_ms` totals instead (inclusive and leaf keep
separate totals -- they measure different things and must not be
added together), measured as that piece's own distance from the
boundary it was cut at, not the length of the resulting piece. Each
`per_interval` row (`perf` or `py-spy` alike) keeps its 20
highest-time/highest-count frames; the printed summary shows the top 5
of those per step/phase.

Every CPU derived file's own `data` also carries top-level `rank`/`pid`
fields (the `--steps` file's own first interval line, not the `--pid`
filter above, which can differ or be dropped entirely under
`--include-other-processes`). This matters because every rank sharing
one `--replica`/`--attempt` resolves to the same `record_id` (RFC #169
section 8): without `rank`/`pid` in the content itself, two ranks' CPU
derived files under the same `derived/<replica>-<attempt>/` tree would
be indistinguishable by `record_id` alone. For the same reason,
`--extractor cpu` refuses outright (`derived.RankCollisionError`) when
that tree already holds a CPU derived file for a *different* rank than
this run's own -- give each rank its own `--out-dir` (or
`--replica`/`--attempt`) instead of sharing one `derived/` tree across
ranks.

```bash
cd examples/tools/kernel-bench
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export ACCELBENCH_RUN_ID=run1 ACCELBENCH_RUN_KIND=workload ACCELBENCH_ATTEMPT=a1

python train.py &
train_pid=$!
perf record -e task-clock -k CLOCK_MONOTONIC -g -p "$train_pid" -o perf.data &
perf_pid=$!
python -m accelbench_step pyspy-sidecar --out pyspy.sidecar.json -- \
    py-spy record --pid "$train_pid" --format chrometrace --output pyspy.json &
pyspy_pid=$!
wait "$train_pid"
kill "$perf_pid" 2>/dev/null; wait "$perf_pid" 2>/dev/null
wait "$pyspy_pid"
perf script -i perf.data -F comm,pid,tid,time,period,event,ip,sym,dso > perf.script.txt
python -m accelbench_attribution attribute --extractor cpu \
    --run-id "$ACCELBENCH_RUN_ID" --attempt "$ACCELBENCH_ATTEMPT" \
    --out-dir /path/to/run/directory \
    --steps "artifacts/0-$ACCELBENCH_ATTEMPT/steps-rank0.jsonl" \
    --perf perf.script.txt --pyspy pyspy.json --pyspy-sidecar pyspy.sidecar.json
```

Neither `--replica` nor `--attempt` is required on this command line: both
default to whatever the step file's own first line says, and the CLI
refuses with a specific error if a value you *did* pass disagrees with it
-- pass them explicitly only when you want that check (for example
`--attempt "$ACCELBENCH_ATTEMPT"` above, to fail loudly on a stale step
file from a previous run rather than silently reading it). Reading the
step file itself applies the same check to every line, not only the
first: a file whose interval lines disagree on `run_id`, `replica`,
`attempt`, `rank` or `pid` is rejected outright, rather than read as if
it were one rank's own, uninterrupted history.

Only formats that keep per-sample times are accepted. An aggregated `perf
report` summary, a folded/flamegraph stack text, or a non-chrometrace
`py-spy` JSON (for example speedscope) is refused with a specific error
naming what was expected instead -- "an aggregated flame graph cannot be
split by step" (RFC #169 section 14).

### Known limitation: `perf`'s own samples can land entirely in `unattributed` on a very short step

A 180-step, sub-millisecond-per-step training loop capture had all 3,151 `perf` samples land in
`unattributed`, even though every sample was real and symbol-resolved, while the same run's
`py-spy` samples attributed normally (138/138 `per_interval` rows non-empty). This extractor's own
time-window join is exact (a sample's timestamp either falls inside a step/phase interval or it
does not), so the join itself is not the cause. One candidate explanation is `perf`'s own sampling
period being coarser than this particular step's duration -- but that has not been confirmed on
this capture, and a coarse period alone would not obviously explain *every* sample landing outside
every step rather than some of them. On a capture with the same symptom, check `perf record`'s own
sampling period (`-F`/`-c`) against the step's duration; treat the symptom as unexplained, not as
this benign cause, until that check (or another) actually accounts for it, and prefer `py-spy` for
a step this short in the meantime.

### The `--pyspy-sidecar` file

`py-spy record` has no way to stamp the step-file clock onto its own
capture, so this file records when `py-spy` was *started*, on the same
clock the step file uses. `python -m accelbench_step pyspy-sidecar` (shown
in the command block above) writes it for you; its shape, read by
`cpu_attribution.read_pyspy_sidecar`:

```json
{
  "schema": "accelbench/pyspy-sidecar/v1alpha1",
  "capture_start_CLOCK_MONOTONIC_ns": 123456789012345,
  "uncertainty_ns": 500000
}
```

`capture_start_CLOCK_MONOTONIC_ns` is a `CLOCK_MONOTONIC` reading, on the
same host and in the same clock domain as the step file, taken as close as
possible to when `py-spy` started recording; `uncertainty_ns` is how far
that reading could be from the true capture start. The shipped writer only
bounds its own process-launch overhead, not `py-spy`'s internal attach
latency (the time `py-spy` itself spends resolving the target's symbols
before its first sample) -- treat `uncertainty_ns` as a lower bound on the
true uncertainty, not an exact figure; see
[`../accelbench_step/README.md`](../accelbench_step/README.md#writing-the-py-spy-sidecar).

## CLI

`python -m accelbench_attribution attribute --extractor {nsys,cpu} ...`
writes `derived/<replica>-<attempt>/<n>/<extractor>-<extractor_version>.json`
under `--out-dir` (`kernel_bench.ids.derived_path`), picking the next
unused `<n>` unless `--n` is given. The write itself is write-once
(RFC #169 section 7): an explicit `--n` that already names a file raises
`FileExistsError` rather than overwriting it, so re-running the exact
same `--n` by hand after a first successful run is refused, loudly, not
silently replaced. The default `--n` (when `--n` is not given) picks the
smallest directory number not already used under that `--replica`/
`--attempt` and retries at the next one if a concurrent invocation
claims it first, so only an *explicit* `--n` can ever surface
`FileExistsError` to the caller. stdout prints exactly one line per
derived file written: the path -- this is the stable, scriptable part of
the contract. Everything described below goes to stderr instead, so a
script that only wants the path can still pipe stdout without filtering.
Exit status is `0` on success, `1` when a required input could not be
read or parsed (a refused aggregated CPU format, an unreadable SQLite
database, ...), or `2` for invalid arguments (the same convention
`argparse`'s own `error()` already uses). `python -m accelbench_step
pyspy-sidecar` (the separate, `accelbench_step`-side command that wraps
`py-spy record` -- see its own README) instead forwards `py-spy`'s own
exit code as its own, and always writes the sidecar file once `py-spy`
exits, even when that exit was non-zero, so a later `cpu-step-attribution`
run has the capture-start timestamp to read regardless of whether the
capture itself failed partway through.

### How to read the derived file

Right after writing the path, the CLI also prints a short, human-readable
summary of the same data to stderr -- pass `--no-summary` to suppress it.
For `nsys-step-attribution`, over a capture with one step holding a
`forward` and a `backward` phase, it looks like this (the exact text
`render_nsys_summary` produces for `tests/unit/test_nsys_attribution.py`'s
own `test_readme_sample_summary_is_generated_not_hand_written`, pinned
there so this sample cannot drift from the real code's own output):

```text
nsys-step-attribution summary

step 3:
  wall=97.400ms kernel=79.570ms non_kernel_gap_per_execution=17.830ms calls=1
    48.020ms x1 ampere_bf16_s16816gemm_bf16_256x128_ldg8_f2f_stages_32x3_nn
    18.200ms x1 ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn aten_op=aten::mm shapes=[[2048, 4096], [4096, 4096]]
    9.400ms x1 flash::flash_fwd_splitkv_kernel<...> aten_op=_vllm_fa2_C::varlen_fwd shapes=[[1, 14, 64], [18662, 64, 2, 64], [18662, 64, 2, 64], [1, 14, 64], [2], [2], [1], [], [1, 32], [], [], [], [], [], [], [], [], [], [], [], [], []]
    3.950ms x1 fused_elementwise_kernel

step 3 / phase backward:
  wall=55.300ms kernel=48.020ms non_kernel_gap_per_execution=7.280ms calls=1
    48.020ms x1 ampere_bf16_s16816gemm_bf16_256x128_ldg8_f2f_stages_32x3_nn

step 3 / phase forward:
  wall=42.100ms kernel=31.550ms non_kernel_gap_per_execution=10.550ms calls=1
    18.200ms x1 ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn aten_op=aten::mm shapes=[[2048, 4096], [4096, 4096]]
    9.400ms x1 flash::flash_fwd_splitkv_kernel<...> aten_op=_vllm_fa2_C::varlen_fwd shapes=[[1, 14, 64], [18662, 64, 2, 64], [18662, 64, 2, 64], [1, 14, 64], [2], [2], [1], [], [1, 32], [], [], [], [], [], [], [], [], [], [], [], [], []]
    3.950ms x1 fused_elementwise_kernel

Try the highest-time suggested kernel in isolation (step 3, ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn):
  python -m kernel_bench bench --op gemm --shapes 2048x4096x4096 --dtype bf16
```

The whole-step row (`step 3:`) is inclusive of both phases -- its
`kernel_time_ms` (79.570ms) is the two phases' own 31.550ms and 48.020ms
added together, and its `top_kernels` list is the union of theirs, not a
third, separate measurement. The suggested command names `step 3` here
(the whole-step row), not `step 3 / phase forward`, even though the
gemm kernel it is built from is the same one the `forward` row also
lists at the same `time_ms`: `render_nsys_summary` keeps the first row
it sees with the current highest `time_ms` and only replaces it on a
*strictly greater* one (see its own `>`, not `>=`, comparison), and
`per_interval` lists the whole-step row before either phase.

For `cpu-step-attribution` reading a `py-spy` capture, the same shape but
with sampled CPU time and frames instead of kernel time:

```text
pyspy-step-attribution summary

step 3 / phase forward:
  sampled=12.400ms
  top CPU frames (leaf, by sampled time):
    8.100ms (65.3%) forward (model.py)
    2.300ms (18.5%) <built-in method torch._C._nn.linear>
```

To pull the same numbers straight out of the derived JSON file yourself
(for example in a script, or when `--no-summary` was passed), the top
kernels for one step/phase are under `.data.per_interval[]`:

```bash
jq '.data.per_interval | sort_by(-.wall_time_ms) | .[0:5] |
    .[] | {step, phase, wall_time_ms, kernel_time_ms}' derived-file.json
```

The suggested `kernel_bench bench` command line is built from the single
`top_kernels` entry with the highest `time_ms` that has a
`case_suggestion`, scanning every `per_interval` row for it (there may
be none, for example when `--pytorch=autograd-shapes-nvtx` was not
used, or when no captured kernel mapped onto an op `kernel_bench` has).
A `top_kernels` entry's own `time_ms` is already that kernel name's
total device time *within its own row* (one step/phase interval) --
scanning every row for the single highest such entry is not the same
as summing one kernel's time across every interval it happens to
appear in, which could make a different kernel's grand total the
larger one even though no single row of its own ever ranks highest.
When `case_suggestion["dtype"]` is `None`
(the kernel's name did not plainly say `bf16`/`fp16`), the printed command
omits `--dtype` and adds a note instead, naming `observed_dtype` when one
was found in the kernel's name -- `kernel_bench`'s own CLI default
(`bf16`) then applies, which may not be the dtype that kernel actually
ran. See [`summary.py`](summary.py) for the renderer, and
`nsys_attribution.py`'s `_case_suggestion` docstring for how shapes and
dtypes are read.

When no kernel has a `case_suggestion` but the highest-time *recognized*
op has a stated reason instead (`case_suggestion_unavailable`; the vLLM
attention kernel above is the one real example today -- see its own
"Known issue" above), the summary prints that reason instead of the
generic "re-run with `--pytorch=autograd-shapes-nvtx`" suggestion, which
would be misleading when the real gap is structural, not missing data:

```text
No kernel_bench case could be suggested for the highest-time recognized op (flash::flash_fwd_splitkv_kernel<...>):
  _vllm_fa2_C::varlen_fwd's key/value are vLLM's paged KV-cache buffer (shape [18662, 64, 2, 64]), not a per-call tensor: the real per-sequence context length (s_kv) lives in block_table's and cu_seqlens_k's own values, which --pytorch=autograd-shapes-nvtx's shapes-only capture never records, so no kernel_bench attention case (a dense, uniform-length [B, H, S, D] shape) can be built from this call. Read from the capture: total_q=512, h=14, d=64, b=256 sequences (from cu_seqlens_q). kernel_bench would need an attention case that accepts real per-sequence lengths and a paged KV cache, not a single uniform S across the batch.
```

## Known issues

| Issue | What happens | What to do |
| --- | --- | --- |
| CUDA graph replay attribution is not checked on real hardware | `nsys-step-attribution` assumes CUPTI attributes a graph-replayed kernel's own `correlationId` to the specific replay's own launch call (`cudaGraphLaunch`), not to the capture-time launch; this has not been checked against a real `nsys` capture of a CUDA-graph-using workload | Verify against a real capture of a workload that uses CUDA graphs (for example vLLM's `enforce_eager=False`) before relying on this for such a workload; a kernel whose graph replay is *not* attributed this way would show up as `unattributed` with a non-trivial `kernel_time_ms`, which is itself a visible signal that this assumption needs revisiting |
