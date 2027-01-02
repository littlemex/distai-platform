# accelbench_step

The optional helper of [RFC #169](https://github.com/littlemex/distai-platform/issues/169)
section 14: the workload side of the loop that turns "this vLLM / RL number
is slow" into "these kernels and these CPU functions in this step and
phase" (see [`../README.md`](../README.md) for the harness this package's
output eventually feeds into, once a slow kernel has been found).

It reads the `ACCELBENCH_*` environment variables, opens NVTX ranges in the
`accelbench.step` / `accelbench.phase.<phase>` domains, and appends one
line per finished step or phase to this rank's step file,
`artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl`. It is a separate
package from `kernel_bench/` (the stdlib-only core of this directory), but
it does import from it (`kernel_bench.ids`, for the default ids below) --
copying only this directory's `accelbench_step/` subdirectory into a
training image is not enough; copy `kernel_bench/` alongside it, or install
this whole `kernel-bench` directory as a package. Its only *external*
dependency is NVTX bindings, and it keeps writing the step file --
correctly, just without GPU-visible NVTX ranges -- when they are not
installed, so adding it to a training or inference loop never adds a hard
new one.

## Installing

```bash
cd examples/tools/kernel-bench   # this directory; `python -m accelbench_step`
                                  # and `from accelbench_step import ...` both
                                  # need it on PYTHONPATH
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
pip install "nvtx>=0.2.10"
```

`nvtx` is optional: without it, `step`/`phase` still measure with
`time.monotonic_ns()` and still write the step file; only the NVTX ranges
(visible in an `nsys` capture) are skipped. `0.2.10` is the version this
was checked against; it is the first to accept the `payload=` keyword that
carries the step number into the capture (older `nvtx` releases either
reject the keyword outright or accept it and silently drop it -- there is
no reliable fallback, so this is a hard minimum, not a suggestion).

## Environment variables

`ACCELBENCH_RUN_ID` needs to be set before the first `step()`/`phase()`
call (an unset one raises `RunIdentityError` immediately). The others are
optional from this package's own point of view:

```bash
export ACCELBENCH_RUN_ID=run1        # required; identifies this training/serving run
export ACCELBENCH_RUN_KIND=workload  # not read by this package at all; kernel_bench.cli's
                                      # resolve_run_id reads it to decide whether an inherited
                                      # ACCELBENCH_RUN_ID is used directly (kind bench) or
                                      # becomes this run's origin while a new one is generated
                                      # (kind workload)
export ACCELBENCH_REPLICA=0          # optional; defaults to 0 off-cluster
export ACCELBENCH_ATTEMPT=a1         # optional off-cluster; see "What it does not do" below
```

The step file this process writes lands under the *training process's own
current working directory* (`./artifacts/<replica>-<attempt>/
steps-rank<rank>.jsonl` by default) -- run the training script from the
same directory every time, or note the path it actually used, since the
attribution CLI (below) needs that exact path later.

## The two building blocks

```python
from accelbench_step import step, phase

with step(global_step):
    with phase("forward"):
        loss = model(batch)
    with phase("backward"):
        loss.backward()
```

`phase` picks up the number of its enclosing `step` automatically; nothing
else needs to know the step number. Pass `step_n=` to `phase(...)` to
override that instead -- useful when a phase is written outside any
enclosing `with step(...):` block, for example from a callback that only
knows the step number by another route. A phase's own `name` must match
`[a-z][a-z0-9_]*`; a name that does not is rejected eagerly, at
construction, with `ValueError`, rather than only once the range is
opened. A malformed `ACCELBENCH_RUN_ID` or `ACCELBENCH_ATTEMPT` is
rejected the same way, with `RunIdentityError`, the first time either is
read. Both also work as decorators, for a
function that runs once per step or phase and reads its own number or name
from somewhere else at call time (give a zero-argument callable instead of
a plain value):

```python
@step(lambda: trainer.global_step)
def training_step(batch):
    ...
```

Each process keeps exactly one step-file writer open at a time, cached in
module state and reused across calls. A fork inherits that cached writer
by value; this is only detected -- and refused -- the *next* time the
forked process itself enters `step()`/`phase()` (not at fork time
itself), when the cached writer's own recorded pid (captured when it was
constructed) no longer matches the current process's pid, and
`accelbench_step` raises `RuntimeError` naming both pids. A fork landing
between one block's own `__enter__` and that same block's `__exit__` is
not caught there: `__exit__` writes through the already-resolved writer
object directly, so the child's own interval line is still appended,
under its own real pid, to the same file the parent is writing to. That
particular mix is only caught afterwards, by `stepfiles.read_step_file`
(below), not by this package at write time. Call `accelbench_step.close()`
in a newly forked child before its first `step()`/`phase()`, and give the
child its own identity (a distinct `RANK` or `ACCELBENCH_ATTEMPT`) if it
needs to write its own step file.

Changing replica, attempt, or rank mid-process moves to that identity's
own `steps-rank<rank>.jsonl` path, under a different `<replica>-<attempt>`
directory, opening (or reopening) a writer there. If that path already
has an interval line written under a different `(run_id, replica,
attempt, rank, pid)`, the writer's own constructor refuses with
`ValueError` rather than silently merging the two; a process returning
to an identity it already used earlier in the same run appends normally,
since its pid and the other four fields are unchanged from before. This
check only looks at interval lines -- a file holding nothing but its own
`clock_pair` line (the schema line written once, before the first
interval) has no identity recorded yet, and accepts any writer. A refused
switch leaves the *previous* identity's writer intact: still open,
cached, and usable again under its own identity, because the new writer
is built, and only swapped in, before the old one is closed -- a failed
switch does not leave a closed-but-still-cached writer behind for the
next call that legitimately returns to the old identity.

## Wrapping a training loop (forward / backward / optimizer)

```python
from accelbench_step import step, phase

for i, batch in enumerate(data_loader):
    with step(i):
        with phase("forward"):
            loss = model(batch)
        with phase("backward"):
            loss.backward()
        with phase("optimizer"):
            optimizer.step()
            optimizer.zero_grad()
```

## Wrapping an RL loop (rollout / score / update)

```python
from accelbench_step import step, phase

for i in range(num_iterations):
    with step(i):
        with phase("rollout"):
            trajectories = actor.rollout(env, batch_size)
        with phase("score"):
            rewards = reward_model.score(trajectories)
        with phase("update"):
            policy.update(trajectories, rewards)
```

## Wrapping a vLLM engine step (prefill / decode)

`accelbench_step/vllm_hook.py` ships one tested hook for vLLM's
offline/online `EngineCore.step()` loop:

```python
import accelbench_step.vllm_hook as vllm_hook

vllm_hook.install()   # call once, any time before the engine is constructed
```

```python
from accelbench_step.vllm_hook import CHECKED_VLLM_VERSIONS
print(CHECKED_VLLM_VERSIONS)   # the only vllm versions this was checked against
```

`install()` raises `VllmVersionError` with a clear message on any other
`vllm` version, or when the installed version's `EngineCore` has neither
known step-loop method at all (a reorganized class a version bump should
have caught), rather than silently patching something that may not exist
or behave differently there -- check the message against the installed
`vllm.__version__` before reporting it as a bug.

It wraps **both** `EngineCore.step` and `EngineCore.step_with_batch_queue`
(whichever the class actually has), not `step` alone: `EngineCore.
run_busy_loop` calls one or the other, decided once per engine instance
from `vllm_config.max_concurrent_batches`, and vLLM 0.34.0's own default
(`async_scheduling=True`) always picks `step_with_batch_queue`; patching
`step` alone would silently instrument nothing at all on that default
config, with no exception and no step file ever written, on a server
that served every request successfully. Each wrapped call opens one
`step(engine_step_n)` NVTX range, with a nested `phase("prefill")` or
`phase("decode")` range around the same call depending on whether the
scheduler's waiting queue is non-empty going into it -- a heuristic read
from the scheduler's own queue, not a stage name vLLM itself reports: a
single step can both admit a new request into the running batch and
decode requests already running, so `prefill`/`decode` only names which
one happened to be true at the time the step started. There is currently
no supported hook for the older `LLMEngine`/`AsyncLLMEngine` classes.

`--enforce-eager` changes the performance being measured (it disables
CUDA graphs): decide, before capturing, whether the question is "how fast
is this engine in production" (graphs on, the default) or "what do the
individual kernels look like" (graphs off, needed for some profilers to
see kernel boundaries at all) -- the two captures are not comparable to
each other.

With vLLM's own default (`VLLM_ENABLE_V1_MULTIPROCESSING=1`), `EngineCore`
runs in a second process, not the one that calls `install()`: whether the
patch above actually reaches it depends on vLLM's own multiprocessing
start method, decided lazily the first time that second process is about
to be launched. `fork` (vLLM's own default) forks this process's own
memory -- including the already-patched `EngineCore` class -- so calling
`install()` any time before that fork is enough, exactly as above.
`spawn` (which vLLM itself forces instead, overriding
`VLLM_WORKER_MULTIPROC_METHOD`, whenever this process has already
initialized CUDA before the engine is constructed, or set explicitly, or
under a Ray actor, NUMA-pinned CPUs, or WSL) starts a second process with
no shared memory at all, which re-imports `vllm.v1.engine.core` from
scratch: this process's own patched class is never seen there, so a plain
call to `install()` instruments nothing, silently -- no exception, no
step file, a server that still serves every request successfully.
`install()` warns (`RuntimeWarning`) rather than refusing when it can
tell at call time that `spawn` already applies
(`VLLM_WORKER_MULTIPROC_METHOD=spawn` already set, or `torch` already
imported into this process with CUDA already initialized) -- this is
necessarily best-effort, checked once, at call time, so a warning's
absence is not a guarantee either; call `install()` as early as
practical, before this process does any of its own GPU/CUDA work, to
keep `fork` in effect for as long as possible.

### Reaching the engine-core process either way: the `vllm.general_plugins` entry point

`install()` alone cannot reach a `spawn`-started engine-core process from
here at all -- there is no portable way to run code inside a process that
starts by re-importing everything from scratch, after the fact. vLLM
itself solves exactly this for its own plugins: `vllm.plugins.
load_general_plugins` loads every entry point registered under the
`vllm.general_plugins` group, and calls each with no arguments, inside
`EngineCore.__init__` itself -- in *every* process a vLLM installation
starts that constructs an `EngineCore` at all (vLLM's own comment: "Default
plugins group will be loaded in all processes"), before `step_fn` is
bound, `fork` or `spawn` alike, since each such process runs that same
`__init__` fresh and loads its own plugins there.

This package's own `pyproject.toml` registers exactly that:

```toml
[project.entry-points."vllm.general_plugins"]
accelbench_step = "accelbench_step.vllm_hook:_general_plugin_entry_point"
```

Reaching this route needs the package actually **installed**, not only
importable off `PYTHONPATH` the way everything else in this README runs
-- entry points are read from installed distribution metadata, not from
source alone. Install it editable, so this source tree stays the one
copy rather than a second one `pip` would otherwise build and freeze:

```bash
pip install -e examples/tools/kernel-bench
```

`_general_plugin_entry_point` is a deliberate no-op unless
`ACCELBENCH_VLLM_HOOK=1` is also set in the environment the engine-core
process itself runs under -- merely having this package installed in some
shared environment (a container image, a venv several unrelated jobs
share) must never change a vLLM run that neither needs nor asked for
this hook:

```bash
export ACCELBENCH_RUN_ID=run1 ACCELBENCH_RUN_KIND=workload ACCELBENCH_ATTEMPT=a1
export ACCELBENCH_VLLM_HOOK=1
vllm serve Qwen/Qwen2.5-0.5B-Instruct --enforce-eager
```

When the hook *is* enabled this way on an unchecked `vllm` version, or one
whose `EngineCore` has neither known step-loop method, `VllmVersionError`
still propagates out of `EngineCore.__init__` and fails that process's own
construction loudly -- vLLM's own plugin loader calls a loaded plugin's
callable with no exception handling of its own around that call, and
opting in with `ACCELBENCH_VLLM_HOOK=1` on an unchecked `vllm` must not
silently instrument nothing instead, the same "pinned, not best-effort"
stance `install()` itself takes.

Both routes can be active at once without conflict -- patching is
idempotent (`patch_engine_core_step`'s own `_accelbench_wrapped` marker) --
so calling `install()` directly is still useful under `fork` even with the
entry point also registered, and neither is required: pick whichever fits
how the engine gets started. The vLLM project's own serving image's entry
point (`vllm serve`) is a plain CLI process that does no GPU/CUDA work of
its own before constructing the engine, so a preload that calls
`install()` before that construction keeps the default `fork` start
method in effect without needing the entry-point route at all; the
entry-point route is the one that also reaches a *spawned* `EngineCore`
process, which `install()` alone cannot do (see above). Setting `VLLM_ENABLE_V1_MULTIPROCESSING=0` runs
`EngineCore` in this same process instead, sidestepping this fork/spawn
question entirely, at the cost of the isolation and restart behavior the
second process otherwise gives vLLM.

### The paged-attention per-step histogram (Issue #184)

`nsys-step-attribution`'s own `case_suggestion` for vLLM's paged-attention
kernel (`_vllm_fa2_C::varlen_fwd`) cannot be built from that kernel's real
call shape alone: its key/value argument is a shared, fixed-size paged
KV-cache buffer, and the per-sequence context length each call actually
attends to lives in `block_table`/`cu_seqlens_k`'s own *values*, never in
any tensor's *shape* -- see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md).
The scheduler that builds `block_table`/`cu_seqlens_k` already knows those
lengths; this hook reads them there, at the one place the real values
exist, and writes a size-bounded histogram instead of the unbounded raw
per-sequence list:

```python
vllm_hook.install(paged_attention=True)
```

or, under the entry-point route:

```bash
export ACCELBENCH_VLLM_HOOK=1 ACCELBENCH_PAGED_ATTENTION_HOOK=1
vllm serve Qwen/Qwen2.5-0.5B-Instruct --enforce-eager
```

`ACCELBENCH_PAGED_ATTENTION_HOOK=1` is read independently of
`ACCELBENCH_VLLM_HOOK=1`: opting into the step/phase hook never silently
opts into this one too, since wrapping `scheduler.schedule()` on every
step is its own added overhead. With both set (or `install
(paged_attention=True)` called directly), every
`EngineCore.step`/`step_with_batch_queue` call also wraps
`self.scheduler.schedule()` for the duration of that one call, reads
vLLM's own `SchedulerOutput.num_scheduled_tokens` (each request's new
tokens this step -- its own query length) and each scheduled request's
own `num_computed_tokens` (tokens already cached -- added to the query
length gives that sequence's own KV length), and writes one line per step
to `artifacts/<replica>-<attempt>/paged-attention-rank<rank>.jsonl`, next
to (never inside) the regular `steps-rank<rank>.jsonl`: `num_sequences`
and a `[[length, count], ...]` histogram of the query lengths and of the
KV lengths that step (`kernel_bench.paged_kv.lengths_histogram`), not the
raw per-sequence lists -- a serving batch can hold thousands of sequences,
and a `case_suggestion` needs only what `kernel_bench.paged_kv.
expand_histogram` can rebuild from it, a distribution, not an ordered
pairing. Reading `scheduler`/`requests`/`SchedulerOutput` this way is
best-effort, not part of this module's "pinned, not best-effort" stance
for `step`/`step_with_batch_queue` elsewhere: a scheduler shape this glue
cannot read simply records nothing for that step, it never raises
`VllmVersionError` the way an unrecognized `EngineCore` shape does.

This hook never writes the file at all when it is not enabled (no empty
file, no partial one); when it is enabled but an engine step schedules
nothing, it writes no line for that step either, matching
`accelbench_step.paged_attention.paged_attention_step`'s own no-op for
zero sequences.

## What it does not do

It does not decide `run_id`, `replica` or `attempt`; those come from the
environment (cluster glue sets them on a Job, per RFC #169 section 7).
Off-cluster, `replica` defaults to `0` and `run_id` must still be set
explicitly, but `attempt` does **not** default to the literal `"0"` --
two unrelated runs that both left it at a fixed `"0"` would collide on one
step file path and merge silently -- it defaults to a random id, generated
once per process and reused for every step/phase write in that process
(`kernel_bench.ids.default_attempt`), so the step file path itself is only
as stable as one process's lifetime off-cluster, by design. A reader of
that same process's step file (`accelbench_attribution`'s CLI, below) still
requires its own `--run-id` explicitly and only checks it against the step
file's own first interval line (refusing on a mismatch); `--replica` and
`--attempt`, left unset, are instead filled in from that same line rather
than guessing a default of their own, for exactly this reason -- see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md).
It does not write the run record of
[RFC #118](https://github.com/littlemex/distai-platform/issues/118) or the
GPU core dump environment variables of RFC #169 section 14 -- both stay
cluster glue's job. It does not read or interpret step files; see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md)
for the tools that do.

## Writing the py-spy sidecar

`py-spy record` has no way to stamp the step-file clock onto its own
capture, so a sidecar JSON file records when this process *started*
py-spy, on the same clock the step file uses. Ship this instead of writing
it by hand:

```bash
python -m accelbench_step pyspy-sidecar --out pyspy.sidecar.json -- \
    py-spy record --pid "$TARGET_PID" --format chrometrace --output pyspy.chrometrace.json
```

This brackets its own `subprocess.Popen()` call with two clock readings and
writes the first (taken immediately before `py-spy` is launched) as
`capture_start_CLOCK_MONOTONIC_ns` and the full spread between the two as
`uncertainty_ns`. It is honest about what it does and does not bound: it
measures *this tool's own* launch overhead, not py-spy's internal attach
latency (the time py-spy itself spends resolving the target's symbols
before its first sample) -- `uncertainty_ns` is a lower bound on the true
uncertainty, not an exact figure. See
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md)
for how `--pyspy-sidecar` consumes this file.

Ending the capture by sending `SIGINT` or `SIGTERM` to the target process
(py-spy's own normal exit path once its target disappears) still works the
same as running `py-spy record` directly. `pyspy-sidecar` also accepts
either signal sent to *itself*: it installs `SIGINT`/`SIGTERM` handlers
before launching `py-spy` and forwards whichever one it receives straight
to the `py-spy` child instead of swallowing it. Without this, Python's own
default handling of either signal (raising `KeyboardInterrupt` for
`SIGINT`, terminating the process outright for `SIGTERM`) ends the wrapper
without forwarding anything to `py-spy`, leaving it running, orphaned,
with no sidecar ever written for it; sending `Ctrl-C`, or a plain
`kill <pid>`, to the wrapper's own process now ends the capture the same
way signaling `py-spy`'s pid directly would. Either way, the sidecar is
written once `py-spy` actually exits, and the previous signal handlers
are restored before `pyspy-sidecar` returns.
