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
package from `kernel_bench/` (the stdlib-only core of this directory): its
only dependency is NVTX bindings, and it keeps writing the step file --
correctly, just without GPU-visible NVTX ranges -- when they are not
installed, so adding it to a training or inference loop never adds a hard
new dependency.

## Installing

```bash
pip install nvtx
```

Optional. Without it, `step`/`phase` still measure with
`time.monotonic_ns()` and still write the step file; only the NVTX ranges
(visible in an `nsys` capture) are skipped.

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
else needs to know the step number. Both also work as decorators, for a
function that runs once per step or phase and reads its own number or name
from somewhere else at call time (give a zero-argument callable instead of
a plain value):

```python
@step(lambda: trainer.global_step)
def training_step(batch):
    ...
```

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

A vLLM-style engine step batches requests at different stages; "phase"
here is the stage the step as a whole is in, not a per-request split
(RFC #169 section 14: "In serving, a request normally spans many engine
steps: each engine step is its own span with `accelbench.step`").

```python
from accelbench_step import step, phase

engine_step_n = 0
while engine.has_unfinished_requests():
    with step(engine_step_n):
        output = engine.step()  # one scheduler iteration: prefill, decode, or mixed
        stage = "prefill" if engine.step_was_prefill_only() else "decode"
        with phase(stage):
            pass  # the phase line records engine_step_n and stage for this
                  # already-finished step; wrap the actual compute call
                  # instead of engine.step() itself once a specific vLLM
                  # version's scheduler exposes a pre-call hook (PROVISIONAL,
                  # not implemented by this change -- see "What it does not
                  # do" below)
    engine_step_n += 1
```

The `with phase(stage): pass` line above is deliberately the simplest
correct wrapping, not the most precise one: vLLM's own scheduler decides
prefill vs. decode *inside* `engine.step()`, so a wrapping that opens the
`phase` range before the call already knows (from the previous step, or
from the scheduler's queue state) which kind this step is about to run.
Getting the phase boundary to start exactly where the prefill or decode
compute itself starts needs a hook inside the engine step, which is
specific to the serving engine's own version and is a separate change to
`examples/inference/vllm/` (RFC #169 section 13, step 10: "adding it to
existing training and inference examples is a separate issue") -- not
part of this package.

## What it does not do

It does not decide `run_id`, `replica` or `attempt`; those come from the
environment (cluster glue sets them on a Job, per RFC #169 section 7) or
default to `"0"` off-cluster. It does not write the run record of
[RFC #118](https://github.com/littlemex/distai-platform/issues/118) or the
GPU core dump environment variables of RFC #169 section 14 -- both stay
cluster glue's job. It does not read or interpret step files; see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md)
for the tools that do.
