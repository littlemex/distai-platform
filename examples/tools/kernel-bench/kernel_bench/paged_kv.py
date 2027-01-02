"""Paged, variable-length attention: pure index and histogram arithmetic
(RFC #169 section 1's core layer -- standard library only), shared by:

- the ``paged_attention`` case (``kernel_bench.shapes.PagedAttentionShape``)
  and its suite rows (``kernel_bench.suites``);
- the CUDA backend's real tensor gather, in
  ``kernel_bench/backends/cuda/impls.py`` (the implementations) and
  ``accuracy.py`` (the dense-SDPA fp64 reference), both of which call
  ``positions_for_sequence``/``gather_sequence`` below and then index a
  real tensor the same way; and
- the workload-side histogram hook (``accelbench_step.paged_attention``)
  and its ``nsys-step-attribution`` consumer
  (``accelbench_attribution.nsys_attribution``), which both read and
  write the ``lengths_histogram``/``expand_histogram`` shape below.

Issue #184 (depends on #180/#181/#183): vLLM's own paged-attention kernel
(``_vllm_fa2_C::varlen_fwd``) is called with a shared paged KV-cache
buffer and a per-sequence block table, never a dense ``[B, H, S, D]``
tensor the way ``kernel_bench``'s existing ``attention`` op is. This
module is the one place the address math ("which physical block holds
logical position ``i`` of this sequence") and the histogram<->per-
sequence-length conversion are defined, so the CPU-only unit tests
(``tests/unit/test_paged_kv.py``) can check both directly, with hand-built
tiny examples, in the same no-torch-installed process every other core
test runs in (``tests/unit/test_fake_cpu_backend.py``'s own docstring) --
the CUDA backend's real tensor gather is a thin, untested-here wrapper
over this proven index math, not a second definition of it.
"""


def blocks_needed(seq_len, block_size):
    """How many blocks of ``block_size`` slots a sequence of ``seq_len``
    tokens needs (ceiling division, kept in plain integer arithmetic so
    it needs no ``math.ceil`` import either)."""
    if seq_len < 0:
        raise ValueError(f"seq_len must be >= 0, got {seq_len!r}")
    if block_size < 1:
        raise ValueError(f"block_size must be >= 1, got {block_size!r}")
    return -(-seq_len // block_size)


def assign_blocks(seq_lens, block_size):
    """A deterministic block table: every sequence's own blocks are
    consecutive integers, sequence by sequence in order -- block ids
    ``0..blocks_needed(seq_lens[0], block_size)-1`` for sequence 0,
    continuing from there for sequence 1, and so on. Which physical block
    holds which sequence's tokens never affects FLOPs or accuracy, only
    where the values are read from, so any one deterministic,
    reproducible assignment serves a synthetic case as well as any other;
    this is the one kernel_bench's own ``PagedAttentionCase``
    (``backends/cuda/impls.py``) uses to build its KV cache and block
    table. Returns one list of block ids per sequence, each of length
    ``blocks_needed(seq_lens[i], block_size)``."""
    table = []
    next_block = 0
    for n in seq_lens:
        needed = blocks_needed(n, block_size)
        table.append(list(range(next_block, next_block + needed)))
        next_block += needed
    return table


def total_blocks(block_table):
    """The number of blocks a whole block table (one row per sequence, as
    ``assign_blocks`` returns) spans -- the size the backend allocates its
    paged KV cache's own block dimension to."""
    seen = set()
    for row in block_table:
        seen.update(row)
    return len(seen)


def positions_for_sequence(block_table_row, seq_len, block_size):
    """``[(block_id, offset), ...]`` of length ``seq_len``: which (block,
    offset-within-block) holds logical position ``0..seq_len - 1`` of one
    sequence, reading ``block_table_row`` (that sequence's own list of
    block ids, in order) ``block_size`` slots at a time. This is the one
    definition of the paged-KV address mapping every caller uses -- see
    the module docstring."""
    if seq_len < 0:
        raise ValueError(f"seq_len must be >= 0, got {seq_len!r}")
    needed = blocks_needed(seq_len, block_size)
    if len(block_table_row) < needed:
        raise ValueError(
            f"block_table_row has {len(block_table_row)} block(s), not enough for seq_len={seq_len} "
            f"at block_size={block_size} (needs {needed})")
    return [(block_table_row[i // block_size], i % block_size) for i in range(seq_len)]


def gather_sequence(cache, block_table_row, seq_len, block_size):
    """``[cache[block_id][offset] for ...]``: the reference gather itself,
    generic over whatever ``cache`` is -- a plain nested Python list in a
    unit test's hand-built example (``cache[block_id][offset]`` is any
    indexable value, not necessarily a number), or a real paged KV-cache
    tensor in the CUDA backend, indexed the same way. This function never
    assumes a particular container type; it only ever does
    ``cache[b][o]``."""
    return [cache[b][o] for b, o in positions_for_sequence(block_table_row, seq_len, block_size)]


def lengths_histogram(lengths):
    """``[[length, count], ...]``, sorted by length ascending: every
    distinct length in ``lengths`` (a plain list of positive ints, one per
    sequence) paired with how many sequences had it.

    The workload-side hook (``accelbench_step.paged_attention``) writes
    exactly this shape per engine step instead of the raw per-sequence
    list (RFC #169 section 14, Issue #184): what ``nsys-step-attribution``
    needs back is a ``paged_attention`` case to try next, not which
    physical sequence had which length, so a histogram is already the
    right level of detail -- and is far smaller than thousands of raw
    per-sequence lengths on a large serving batch."""
    counts = {}
    for n in lengths:
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise ValueError(f"length must be a positive integer, got {n!r}")
        counts[n] = counts.get(n, 0) + 1
    return [[length, counts[length]] for length in sorted(counts)]


def expand_histogram(histogram):
    """The inverse of ``lengths_histogram``: every length repeated its own
    count times, ascending -- the per-sequence length list a histogram-
    only record (the workload-side hook's own step file, or a suite row
    built from one by ``nsys-step-attribution``'s case suggestion) expands
    back into.

    The expansion is sorted ascending, not in whatever order sequences
    were originally scheduled in: the histogram never carried that order
    to begin with (by design, see ``lengths_histogram``'s own docstring),
    so two calls on the same histogram always agree and a suggested case
    is reproducible."""
    out = []
    for item in histogram:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError(f"histogram entries must be [length, count] pairs, got {item!r}")
        length, count = item
        if (not isinstance(length, int) or isinstance(length, bool) or length < 1
                or not isinstance(count, int) or isinstance(count, bool) or count < 1):
            raise ValueError(f"histogram entry {item!r} must be two positive integers")
        out.extend([length] * count)
    return out


def num_sequences_in_histogram(histogram):
    """The sequence count a histogram implies: the sum of its own counts,
    without building the full expansion (``expand_histogram`` does the
    same validation and is cheap enough here too, but a caller that only
    wants the count -- ``nsys_attribution``'s own sanity check against
    ``cu_seqlens_q`` -- should not have to build and discard a list of
    individually-unneeded lengths to get it)."""
    return sum(_validated_count(item) for item in histogram)


def _validated_count(item):
    if not isinstance(item, (list, tuple)) or len(item) != 2:
        raise ValueError(f"histogram entries must be [length, count] pairs, got {item!r}")
    _length, count = item
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise ValueError(f"histogram entry {item!r} must be two positive integers")
    return count


PAGED_ATTENTION_FLOPS_CONVENTION = (
    "forward only: 4 * q_heads * D * sum of attended (query, key) pairs over every sequence, "
    "multiply-adds counted as two operations (the convention shapes.gemm_flops/attention_flops "
    "also use); a sequence's own pairs are q_len * kv_len, reduced for causal masking (query token "
    "i of the chunk attends to kv positions 0..kv_len-q_len+i inclusive) and capped at "
    "sliding_window keys per query when a window is set; kv_heads does not change the FLOP count, "
    "since a group of q_heads/kv_heads query heads shares one key/value head's own work"
)


def _attended_pairs(q_len, kv_len, causal, sliding_window):
    if q_len < 0 or kv_len < 0:
        raise ValueError(f"q_len ({q_len}) and kv_len ({kv_len}) must both be >= 0")
    if causal and kv_len < q_len:
        raise ValueError(
            f"kv_len ({kv_len}) must be >= q_len ({q_len}) for causal attention: kv_len is the "
            "sequence's own new tokens plus every earlier token any of them may attend to")
    prior = kv_len - q_len if causal else None
    total = 0
    for i in range(q_len):
        count = (prior + i + 1) if causal else kv_len
        if sliding_window is not None:
            count = min(count, sliding_window)
        total += count
    return total


def paged_attention_flops(q_lens, kv_lens, q_heads, head_dim, causal, sliding_window):
    """One call's FLOPs (``PAGED_ATTENTION_FLOPS_CONVENTION``): the sum
    over every sequence of its own attended (query, key) pairs
    (``_attended_pairs``), times ``4 * q_heads * head_dim``. ``q_lens``
    and ``kv_lens`` must be the same length (one entry per sequence);
    ``sliding_window`` is ``None`` for no window."""
    if len(q_lens) != len(kv_lens):
        raise ValueError("q_lens and kv_lens must have the same length (one entry per sequence)")
    if not q_lens:
        raise ValueError("q_lens/kv_lens must not be empty: a paged_attention case needs at least one sequence")
    pairs = sum(_attended_pairs(q, kv, causal, sliding_window) for q, kv in zip(q_lens, kv_lens))
    return 4 * q_heads * head_dim * pairs
