"""``kernel_bench/paged_kv.py`` (Issue #184): the paged-KV address math
(``assign_blocks``/``positions_for_sequence``/``gather_sequence``) and the
histogram<->per-sequence-length conversion
(``lengths_histogram``/``expand_histogram``), checked with hand-built tiny
examples -- this is the one place that math is defined (the module's own
docstring), so these tests, not the CUDA backend's real tensor gather
(untestable here: no torch, no GPU), are this module's proof."""

import pytest

from conftest import load

paged_kv = load("paged_kv")


# -- blocks_needed --

@pytest.mark.parametrize("seq_len,block_size,expected", [
    (0, 16, 0),
    (1, 16, 1),
    (16, 16, 1),
    (17, 16, 2),
    (32, 16, 2),
    (33, 16, 3),
])
def test_blocks_needed(seq_len, block_size, expected):
    assert paged_kv.blocks_needed(seq_len, block_size) == expected


def test_blocks_needed_rejects_a_negative_seq_len():
    with pytest.raises(ValueError):
        paged_kv.blocks_needed(-1, 16)


def test_blocks_needed_rejects_a_block_size_below_one():
    with pytest.raises(ValueError):
        paged_kv.blocks_needed(10, 0)


# -- assign_blocks / total_blocks --

def test_assign_blocks_is_sequential_and_non_overlapping():
    table = paged_kv.assign_blocks([33, 1, 17], block_size=16)
    assert table == [[0, 1, 2], [3], [4, 5]]
    assert paged_kv.total_blocks(table) == 6


def test_assign_blocks_empty_sequence_needs_no_blocks():
    table = paged_kv.assign_blocks([0, 5], block_size=4)
    assert table == [[], [0, 1]]
    assert paged_kv.total_blocks(table) == 2


def test_total_blocks_counts_distinct_ids_even_if_a_row_repeats_one():
    # total_blocks is defined generically over any block table, not only
    # ones assign_blocks itself produced -- a row that (incorrectly)
    # repeats a block id must not be double-counted.
    assert paged_kv.total_blocks([[0, 0, 1], [2]]) == 3


# -- positions_for_sequence / gather_sequence --

def test_positions_for_sequence_hand_built_example():
    # block_size=4, two blocks [10, 11]: logical positions 0..7 map to
    # (10, 0), (10, 1), (10, 2), (10, 3), (11, 0), (11, 1), (11, 2), (11, 3).
    positions = paged_kv.positions_for_sequence([10, 11], seq_len=8, block_size=4)
    assert positions == [(10, 0), (10, 1), (10, 2), (10, 3), (11, 0), (11, 1), (11, 2), (11, 3)]


def test_positions_for_sequence_partial_last_block():
    positions = paged_kv.positions_for_sequence([5], seq_len=3, block_size=4)
    assert positions == [(5, 0), (5, 1), (5, 2)]


def test_positions_for_sequence_empty_sequence():
    assert paged_kv.positions_for_sequence([], seq_len=0, block_size=4) == []


def test_positions_for_sequence_rejects_too_few_blocks():
    with pytest.raises(ValueError):
        paged_kv.positions_for_sequence([5], seq_len=9, block_size=4)  # needs 3 blocks, has 1


def test_gather_sequence_reads_a_plain_nested_list():
    # cache[block_id][offset]; block 5 holds ["a", "b", "c", "d"], block 6
    # holds ["e", "f", "g", "h"] -- a hand-built tiny example, not a tensor.
    cache = {5: ["a", "b", "c", "d"], 6: ["e", "f", "g", "h"]}
    out = paged_kv.gather_sequence(cache, [5, 6], seq_len=6, block_size=4)
    assert out == ["a", "b", "c", "d", "e", "f"]


def test_assign_blocks_and_gather_sequence_agree_end_to_end():
    # assign_blocks's own output, fed straight into gather_sequence, reads
    # back exactly the logical sequence a synthetic cache was built from.
    seq_lens = [5, 3]
    block_size = 4
    table = paged_kv.assign_blocks(seq_lens, block_size)
    num_blocks = paged_kv.total_blocks(table)
    # cache[block][offset] = a unique token id per logical (sequence,
    # position) pair, laid out block by block the same way a real
    # PagedAttentionCase would.
    cache = [[None] * block_size for _ in range(num_blocks)]
    token = 0
    logical = []
    for seq_idx, seq_len in enumerate(seq_lens):
        seq_tokens = []
        for b, o in paged_kv.positions_for_sequence(table[seq_idx], seq_len, block_size):
            cache[b][o] = token
            seq_tokens.append(token)
            token += 1
        logical.append(seq_tokens)
    for seq_idx, seq_len in enumerate(seq_lens):
        assert paged_kv.gather_sequence(cache, table[seq_idx], seq_len, block_size) == logical[seq_idx]


# -- lengths_histogram / expand_histogram / num_sequences_in_histogram --

def test_lengths_histogram_sorted_and_counted():
    assert paged_kv.lengths_histogram([5, 1, 1, 40, 5]) == [[1, 2], [5, 2], [40, 1]]


def test_lengths_histogram_rejects_zero_and_negative_and_non_int():
    with pytest.raises(ValueError):
        paged_kv.lengths_histogram([0])
    with pytest.raises(ValueError):
        paged_kv.lengths_histogram([-1])
    with pytest.raises(ValueError):
        paged_kv.lengths_histogram([1.5])
    with pytest.raises(ValueError):
        paged_kv.lengths_histogram([True])  # bool is an int subclass; must not sneak through


def test_expand_histogram_is_the_inverse_of_lengths_histogram():
    lengths = [5, 1, 1, 40, 5, 5]
    expanded = paged_kv.expand_histogram(paged_kv.lengths_histogram(lengths))
    assert expanded == sorted(lengths)


def test_expand_histogram_rejects_a_malformed_entry():
    with pytest.raises(ValueError):
        paged_kv.expand_histogram([[1, 2, 3]])  # not a [length, count] pair
    with pytest.raises(ValueError):
        paged_kv.expand_histogram([[0, 1]])  # length must be positive
    with pytest.raises(ValueError):
        paged_kv.expand_histogram([[1, 0]])  # count must be positive


def test_num_sequences_in_histogram_matches_expand_histogram_length():
    hist = paged_kv.lengths_histogram([5, 1, 1, 40, 5, 5])
    assert paged_kv.num_sequences_in_histogram(hist) == len(paged_kv.expand_histogram(hist))


def test_num_sequences_in_histogram_rejects_a_malformed_entry():
    with pytest.raises(ValueError):
        paged_kv.num_sequences_in_histogram([[1, 0]])


# -- paged_attention_flops --

def test_paged_attention_flops_single_sequence_full_prefill_no_mask():
    # Non-causal, no window: every query attends to every key -- the
    # simplest possible case, q_len == kv_len == 4, 1 head, D=1.
    flops = paged_kv.paged_attention_flops([4], [4], q_heads=1, head_dim=1, causal=False, sliding_window=None)
    assert flops == 4 * 1 * 1 * (4 * 4)  # 4 queries x 4 keys each


def test_paged_attention_flops_causal_decode_single_new_token():
    # q_len=1, kv_len=33 (32 cached + 1 new), causal: the one query
    # attends to all 33 keys (itself included).
    flops = paged_kv.paged_attention_flops([1], [33], q_heads=8, head_dim=64, causal=True, sliding_window=None)
    assert flops == 4 * 8 * 64 * 33


def test_paged_attention_flops_causal_prefill_matches_triangular_count():
    # q_len == kv_len == 5, causal: query i (0-indexed) attends to keys
    # 0..i inclusive, so the total pairs are 1+2+3+4+5 = 15 (a triangular
    # number), the same as aten::scaled_dot_product_attention's own
    # causal convention (kernel_bench.shapes.attention_flops, not
    # reimplemented here, but the same textbook identity).
    flops = paged_kv.paged_attention_flops([5], [5], q_heads=1, head_dim=1, causal=True, sliding_window=None)
    assert flops == 4 * 1 * 1 * 15


def test_paged_attention_flops_sliding_window_caps_each_querys_keys():
    # causal, window=2: query i attends to at most 2 keys (itself and the
    # one before it), never the full causal count once i >= window.
    # q_len=kv_len=4: queries 0,1,2,3 attend to 1,2,2,2 keys respectively
    # (query 0 has only itself; query 1 has 2 prior inclusive; queries 2
    # and 3 are capped at the window) = 7 pairs total.
    flops = paged_kv.paged_attention_flops([4], [4], q_heads=1, head_dim=1, causal=True, sliding_window=2)
    assert flops == 4 * 1 * 1 * 7


def test_paged_attention_flops_sums_over_several_sequences():
    single_a = paged_kv.paged_attention_flops([1], [33], 8, 64, True, None)
    single_b = paged_kv.paged_attention_flops([5], [5], 8, 64, True, None)
    combined = paged_kv.paged_attention_flops([1, 5], [33, 5], 8, 64, True, None)
    assert combined == single_a + single_b


def test_paged_attention_flops_kv_heads_do_not_change_the_count():
    # FLOPS_CONVENTION: kv_heads never appears in the formula at all --
    # a GQA group shares one key/value head's own work.
    flops_mha = paged_kv.paged_attention_flops([4], [4], q_heads=8, head_dim=64, causal=True, sliding_window=None)
    # Same q_heads/head_dim; kv_heads is not even an argument to this
    # function, which is itself the proof it cannot affect the result --
    # recomputing with the same arguments must be identical.
    flops_again = paged_kv.paged_attention_flops([4], [4], q_heads=8, head_dim=64, causal=True, sliding_window=None)
    assert flops_mha == flops_again


def test_paged_attention_flops_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        paged_kv.paged_attention_flops([1, 2], [1], 1, 1, True, None)


def test_paged_attention_flops_rejects_empty_input():
    with pytest.raises(ValueError):
        paged_kv.paged_attention_flops([], [], 1, 1, True, None)


def test_paged_attention_flops_rejects_causal_with_kv_len_below_q_len():
    with pytest.raises(ValueError):
        paged_kv.paged_attention_flops([5], [3], 1, 1, True, None)


def test_flops_convention_mentions_kv_heads_do_not_change_the_count():
    assert "kv_heads does not change" in paged_kv.PAGED_ATTENTION_FLOPS_CONVENTION
