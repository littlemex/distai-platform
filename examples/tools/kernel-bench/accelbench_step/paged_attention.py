"""accelbench_step's paged_attention hook (Issue #184, RFC #169 section
14): writes, per engine step, the sequence count and the query/KV
length histogram a workload's own scheduler already knows -- never read
from a tensor shape, which cannot carry it -- and, once per run, the
attention config the kernel itself sees (``q_heads``/``kv_heads``/
``head_dim``/``block_size``/``kv_cache_dtype``/``sliding_window``,
``paged_attention_config`` below), read from the engine's own model/cache
config rather than guessed. The motivating example (``kernel_bench``'s
own Issue #184): vLLM's paged-attention kernel shares one fixed-size
KV-cache buffer on every call, so a profiler's shapes-only capture
(``nsys profile --pytorch=autograd-shapes-nvtx``) can see how many blocks
exist, never how much of them any one sequence actually attends to, nor
how many of those blocks' own KV heads belong to one query head under
tensor parallelism -- neither lives in any tensor's shape; the first is
the scheduler's own output (values), the second is the engine's own
config, read once rather than re-derived every step since it does not
change for the life of the engine.

Two layers, the same split every other ``accelbench_step`` module keeps
(``vllm_hook.py``'s own module docstring): ``sequence_lengths_from_
scheduler_output`` below takes plain, duck-typed mappings and imports
nothing beyond the standard library (plus ``kernel_bench.paged_kv``,
itself standard-library-only), so a unit test can check it directly, with
no vllm or torch installed at all, against a fake scheduler output's
shape; only ``vllm_hook.py``'s own installation glue imports the real
vllm package.

A separate file, not a new "kind" of line in the existing steps file
(``accelbench_step/writer.py``'s ``steps-rank<rank>.jsonl``):
``accelbench_attribution.stepfiles.read_step_file`` already checks every
non-``clock_pair`` line there has the step/phase interval shape
(``run_id``/``replica``/``attempt``/``rank``/``step``/``phase``/
``start_ns``/``end_ns``) and that every line shares one
``(run_id, replica, attempt, rank, pid)`` identity; mixing in a
histogram- or config-shaped line would either break that check for every
existing reader of that file, or need it loosened there just for these
two new shapes. ``paged-attention-rank<rank>.jsonl``, written next to it
under the same ``artifacts/<replica>-<attempt>/`` directory, keeps both
files' readers simple; within this one file, ``"kind"`` (``"histogram"``
or ``"config"``, ``PAGED_ATTENTION_STEP_KINDS``) tells its two own line
shapes apart, since both still share one writer identity and one schema
string (see ``nvtx_names.py``'s own comment above those constants)."""

import json
import os
import threading

from kernel_bench import ids as kb_ids
from kernel_bench.paged_kv import lengths_histogram

from .nvtx_names import PAGED_ATTENTION_STEP_KIND_CONFIG as KIND_CONFIG
from .nvtx_names import PAGED_ATTENTION_STEP_KIND_HISTOGRAM as KIND_HISTOGRAM
from .nvtx_names import PAGED_ATTENTION_STEP_SCHEMA as SCHEMA

__all__ = ["sequence_lengths_from_scheduler_output", "paged_attention_step", "paged_attention_config", "close"]

# The fields accelbench_step.vllm_hook's own _attention_config_from_engine
# reads off the real engine and paged_attention_config below writes, in
# this order, on the one "kind": "config" line (Issue #184's own
# follow-up: nsys-step-attribution used to have no authoritative source
# for kv_heads/sliding_window at all, only the always-valid-but-often-
# wrong kv_heads == q_heads guess -- see
# accelbench_attribution/nsys_attribution.py's own
# _paged_attention_suggestion_from_histogram). A single tuple, not
# repeated at each of its three call sites (here, vllm_hook.py's reader,
# and nsys_attribution.py's own merge), so the three can never silently
# drift to different field sets.
ATTENTION_CONFIG_FIELDS = ("q_heads", "kv_heads", "head_dim", "block_size", "kv_cache_dtype", "sliding_window")


def sequence_lengths_from_scheduler_output(num_scheduled_tokens, computed_tokens):
    """``(num_sequences, q_lens, kv_lens)`` read from a vLLM v1
    ``SchedulerOutput``-shaped pair of mappings, never from a tensor.

    ``num_scheduled_tokens``: ``{request_id: int}``, vLLM's own
    ``SchedulerOutput.num_scheduled_tokens`` -- how many *new* tokens this
    step schedules for each request, i.e. that sequence's own ``q_len``
    this step. ``computed_tokens``: ``{request_id: int}``, read from each
    scheduled request's own ``num_computed_tokens`` -- how many tokens
    were already in that sequence's KV cache *before* this step.

    A sequence's own ``kv_len`` is ``computed_tokens.get(request_id, 0) +
    q_len``: the context it attends to this step, already-cached tokens
    plus the new ones this step itself writes (the same ``kv_len``
    convention ``kernel_bench.shapes.PagedAttentionShape`` and
    ``kernel_bench.paged_kv.paged_attention_flops`` use: it is never
    smaller than ``q_len``, since it always includes the new tokens
    themselves). ``computed_tokens`` need not carry an entry for every
    key of ``num_scheduled_tokens`` -- a request scheduled for the first
    time has no prior context at all, read as 0, not a ``KeyError``.

    Returns ``(0, [], [])`` for an empty ``num_scheduled_tokens`` (an
    engine step that scheduled nothing at all -- legal, if unusual; the
    caller decides whether an empty step is still worth a histogram
    line, see ``paged_attention_step``)."""
    q_lens = list(num_scheduled_tokens.values())
    kv_lens = [computed_tokens.get(req_id, 0) + q_len for req_id, q_len in num_scheduled_tokens.items()]
    return len(q_lens), q_lens, kv_lens


class PagedAttentionStepWriter:
    """One rank's ``paged-attention-rank<rank>.jsonl`` (see the module
    docstring for why this is a separate file). Opens (creating parent
    directories) in append mode; every line is independent (unlike the
    steps file, there is no required first "clock_pair" line, since a
    histogram line carries no wall-clock interval to convert between
    clocks for in the first place) -- but every line still carries this
    writer's own ``(run_id, replica, attempt, rank)`` identity, the same
    fields the steps file's own reader checks, so a consumer that joins
    the two files by identity never has to guess which one wrote which
    line under which process."""

    def __init__(self, path, run_id, replica, attempt, rank):
        self.path = path
        self.run_id, self.replica, self.attempt, self.rank = run_id, replica, attempt, rank
        self._config_written = False
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")

    def _identity_fields(self):
        return {"schema": SCHEMA, "run_id": self.run_id, "replica": self.replica, "attempt": self.attempt,
                "rank": self.rank, "pid": os.getpid()}

    def write_step(self, step_n, num_sequences, q_lens_histogram, kv_lens_histogram):
        self._fh.write(json.dumps({
            **self._identity_fields(), "kind": KIND_HISTOGRAM, "step": step_n, "num_sequences": num_sequences,
            "q_lens_histogram": q_lens_histogram, "kv_lens_histogram": kv_lens_histogram,
        }, separators=(", ", ": ")) + "\n")
        self._fh.flush()

    def write_config_once(self, config):
        """Write the one ``"kind": "config"`` line this writer will ever
        write (Issue #184's own follow-up), unless it already has: called
        once, at the first engine step
        (``vllm_hook._record_paged_attention_config``), so a second call
        under the same writer -- more than one patched step-loop method
        name sharing this module's own step counter, or a caller that
        simply calls this more than once -- is a silent no-op rather than
        a second, possibly-stale config line for the same run. ``config``
        is written as given, one key per ``ATTENTION_CONFIG_FIELDS``,
        ``None`` for any key it does not carry -- validating the values
        themselves is ``nsys_attribution._paged_attention_suggestion_
        from_histogram``'s own job, once a suggestion is actually built
        from them, not this writer's."""
        if self._config_written:
            return
        self._fh.write(json.dumps({
            **self._identity_fields(), "kind": KIND_CONFIG,
            **{field: config.get(field) for field in ATTENTION_CONFIG_FIELDS},
        }, separators=(", ", ": ")) + "\n")
        self._fh.flush()
        self._config_written = True

    def close(self):
        self._fh.close()


_lock = threading.Lock()
_state = {"writer": None, "identity": None}


def _identity(environ):
    # Mirrors accelbench_step._writer_for's own identity read
    # (run_id/attempt validated against the Pod-label-safe id rule,
    # replica/rank defaulted to 0 when unset) -- the two writers open
    # under the same identity for the same process, by construction, so
    # a consumer joining both files by (run_id, replica, attempt, rank)
    # never sees a mismatch that the steps file's own writer would not
    # also have produced.
    from . import _default_attempt, _env_rank, _env_replica  # accelbench_step's own helpers, same package

    raw = kb_ids.env_run_identity(environ)
    if raw["run_id"] is None:
        raise kb_ids.RunIdentityError(
            "ACCELBENCH_RUN_ID is not set; accelbench_step.paged_attention needs it to write the "
            "paged-attention step file's run_id field (RFC #169 section 14, Issue #184)")
    kb_ids.validate_run_id(raw["run_id"])
    attempt = raw["attempt"] if raw["attempt"] is not None else _default_attempt()
    kb_ids.validate_run_id(attempt)
    replica = _env_replica(environ)
    return {"run_id": raw["run_id"], "replica": replica if replica is not None else 0,
            "attempt": attempt, "rank": _env_rank(environ)}


def _writer_for(environ):
    environ = os.environ if environ is None else environ
    identity = _identity(environ)
    with _lock:
        if _state["writer"] is None or _state["identity"] != identity:
            path = os.path.join("artifacts", f"{identity['replica']}-{identity['attempt']}",
                                f"paged-attention-rank{identity['rank']}.jsonl")
            old = _state["writer"]
            _state["writer"] = PagedAttentionStepWriter(path, identity["run_id"], identity["replica"],
                                                         identity["attempt"], identity["rank"])
            _state["identity"] = identity
            if old is not None:
                old.close()
        return _state["writer"]


def close():
    """Close the process-wide paged-attention step writer, if one was
    opened (mirrors ``accelbench_step.close``)."""
    with _lock:
        if _state["writer"] is not None:
            _state["writer"].close()
        _state["writer"] = None
        _state["identity"] = None


def paged_attention_step(num_sequences, q_lens, kv_lens, step_n=None, environ=None):
    """Write one paged-attention histogram line for the current engine
    step (RFC #169 section 14, Issue #184): ``num_sequences`` and the
    ``kernel_bench.paged_kv.lengths_histogram`` of ``q_lens``/``kv_lens``
    (raw per-sequence lists in, a histogram out -- see that function's
    own docstring for why a histogram, not the raw lists, is what a later
    ``nsys-step-attribution`` case suggestion needs).

    ``step_n`` defaults to the innermost enclosing ``accelbench_step.
    step(...)``'s own number (the same ``contextvars.ContextVar``
    ``accelbench_step.phase`` already reads for the same purpose), so a
    caller already inside ``with step(n):`` need not repeat it; pass it
    explicitly when this is called from outside any enclosing ``step``
    (for example a hook that reads the scheduler's own output before
    ``step()``'s own context manager has opened).

    A no-op for ``num_sequences == 0``: an engine step that scheduled
    nothing at all has no paged_attention shape to suggest and nothing a
    histogram-to-case conversion could do with an empty list either."""
    if num_sequences == 0:
        return
    from . import _current_step  # accelbench_step's own step-number ContextVar

    resolved_step = step_n if step_n is not None else _current_step.get()
    writer = _writer_for(environ)
    writer.write_step(resolved_step, num_sequences, lengths_histogram(q_lens), lengths_histogram(kv_lens))


def paged_attention_config(config, environ=None):
    """Write this run's one ``"kind": "config"`` line (Issue #184's own
    follow-up): the attention config the kernel on this rank actually
    sees, read by ``accelbench_step.vllm_hook._attention_config_from_
    engine`` from the real engine's own model/cache config (values, not
    a guess) and passed in here as ``config`` -- a mapping holding some
    or all of ``ATTENTION_CONFIG_FIELDS`` (``q_heads``, ``kv_heads``,
    ``head_dim``, ``block_size``, ``kv_cache_dtype``, ``sliding_window``);
    a field this mapping does not carry is written as ``null``, not
    omitted, so every line of this file has the same keys regardless of
    how much of the config the caller could actually read.

    Unlike ``paged_attention_step`` (one line per engine step), this is
    meant to be called once, at the first step -- ``PagedAttentionStep
    Writer.write_config_once`` itself is the one that makes a second call
    for the same writer identity a no-op, not this function, so calling
    it more than once by mistake is harmless rather than silently
    corrupting the file with a second, possibly-different config line."""
    writer = _writer_for(environ)
    writer.write_config_once(config)
