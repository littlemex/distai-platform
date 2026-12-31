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
        # The stage must be known *before* calling engine.step(), from the
        # scheduler's own queue state, so that `phase` wraps the call that
        # actually does the prefill or decode compute -- not a zero-width
        # range opened after engine.step() has already returned and every
        # one of its kernels has already been launched and attributed to
        # (engine_step_n, None) instead (review finding 18).
        stage = engine.scheduler.next_step_stage()  # version-specific; see below
        if stage is not None:
            with phase(stage):
                output = engine.step()
        else:
            # The stage cannot be read ahead of the call on this engine
            # version: omit the phase rather than write one that would
            # mislead a reader into thinking it measured something.
            output = engine.step()
    engine_step_n += 1
```

`engine.scheduler.next_step_stage()` above is illustrative, not a real
vLLM method: whether (and how) the stage of the *next* `engine.step()`
call can be read from the scheduler's own queue state before making the
call is specific to a serving engine's exact version, and is a separate
change to `examples/inference/vllm/` (RFC #169 section 13, step 10:
"adding it to existing training and inference examples is a separate
issue") -- not part of this package. Wrapping `engine.step()` itself in
`phase(stage)` only once that lookup exists is the one correct shape
(review finding 18's fix); a `with phase(stage): pass` written around no
code, as an earlier version of this README showed, is not -- it reports
the kind of step this *was* without ever covering the time or the
kernels that made it one.

## What it does not do

It does not decide `run_id`, `replica` or `attempt`; those come from the
environment (cluster glue sets them on a Job, per RFC #169 section 7).
Off-cluster, `replica` defaults to `0` and `run_id` must still be set
explicitly, but `attempt` does **not** default to the literal `"0"`
(review's second round, finding 11/12: two unrelated runs that both left
it at a fixed `"0"` collided on one step file path and merged silently) --
it defaults to a random id, generated once per process and reused for
every step/phase write in that process (`kernel_bench.ids.
default_attempt`), so the step file path itself is only as stable as one
process's lifetime off-cluster, by design. A reader of that same process's
step file (`accelbench_attribution`'s CLI, below) takes its own
`run_id`/`replica`/`attempt` from the step file's own first interval line
rather than guessing a default of its own, for exactly this reason -- see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md).
It does not write the run record of
[RFC #118](https://github.com/littlemex/distai-platform/issues/118) or the
GPU core dump environment variables of RFC #169 section 14 -- both stay
cluster glue's job. It does not read or interpret step files; see
[`../accelbench_attribution/README.md`](../accelbench_attribution/README.md)
for the tools that do.
