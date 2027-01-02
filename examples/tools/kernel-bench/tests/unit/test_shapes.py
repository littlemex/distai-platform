"""Shape tables: GB1-GB16 of the TLX paper (arXiv:2605.10905) Table 3, and
its Table 6: B=4, H=48, D=128, S in 1024..16384, forward causal (AFC),
forward non-causal (AFN) and backward (ABC, "Non-Causal" in the table)."""

import pytest

from conftest import load

shapes = load("shapes")

PAPER_GEMM = {
    "GB1": (8192, 8192, 1024),
    "GB2": (8192, 8192, 2048),
    "GB3": (8192, 8192, 4096),
    "GB4": (8192, 8192, 8192),
    "GB5": (8192, 8192, 16384),
    "GB6": (442368, 448, 192),
    "GB7": (589824, 256, 128),
    "GB8": (589824, 448, 192),
    "GB9": (589824, 512, 2048),
    "GB10": (1152, 32768, 9216),
    "GB11": (1152, 32768, 12800),
    "GB12": (2048, 64512, 256),
    "GB13": (512, 4096, 64512),
    "GB14": (2304, 1024, 32768),
    "GB15": (2304, 1024, 63488),
    "GB16": (2304, 1024, 65536),
}
SEQ = (1024, 2048, 4096, 8192, 16384)
PAPER_ATTENTION = {}
for prefix, phase, causal in (("AFC", "fwd", True), ("AFN", "fwd", False), ("ABC", "bwd", False)):
    for i, s in enumerate(SEQ, 1):
        PAPER_ATTENTION[f"{prefix}{i}"] = ((4, 48, s, s, 128), phase, causal)

GEMM_PAPER = {r.id: r for r in shapes.GEMM_TABLES["paper"]}
ATTN_PAPER = {r.id: r for r in shapes.ATTENTION_TABLES["paper"]}


@pytest.mark.parametrize("name", sorted(PAPER_GEMM, key=lambda n: int(n[2:])))
def test_gemm_shape(name):
    assert name in GEMM_PAPER, f"{name} missing from the paper GEMM table"
    r = GEMM_PAPER[name]
    assert (r.M, r.N, r.K) == PAPER_GEMM[name]


def test_no_other_gb_names():
    gb = {r.id for rows in shapes.GEMM_TABLES.values() for r in rows if r.id.upper().startswith("GB")}
    assert gb == set(PAPER_GEMM), f"unexpected GB names: {sorted(gb - set(PAPER_GEMM))}"


@pytest.mark.parametrize("name", sorted(PAPER_ATTENTION))
def test_attention_shape(name):
    assert name in ATTN_PAPER, f"{name} missing from the paper attention table"
    r = ATTN_PAPER[name]
    assert ((r.B, r.H, r.S_q, r.S_kv, r.D), r.phase, r.causal) == PAPER_ATTENTION[name]


def test_attention_table_has_only_the_paper_rows():
    assert set(ATTN_PAPER) == set(PAPER_ATTENTION)


def test_extra_tables_are_outside_the_paper():
    paper_g = set(PAPER_GEMM.values())
    for r in shapes.GEMM_TABLES["extra"]:
        assert (r.M, r.N, r.K) not in paper_g, f"{r.id} is a paper shape"
    paper_a = {v[0] for v in PAPER_ATTENTION.values()}
    for r in shapes.ATTENTION_TABLES["extra"]:
        assert (r.B, r.H, r.S_q, r.S_kv, r.D) not in paper_a, f"{r.id} is a paper shape"


def test_ids_are_unique_per_op():
    for op in shapes.OPS:
        ids = [r.id for r in shapes.all_rows(op)]
        assert len(ids) == len(set(ids)), f"duplicate {op} IDs"


def test_resolve_keeps_paper_phase_and_fills_others():
    rows = shapes.resolve("attention", "AFC1,AX1", "bwd", True)
    assert (rows[0].phase, rows[0].causal) == ("fwd", True)
    assert (rows[1].phase, rows[1].causal) == ("bwd", True)


def test_resolve_keeps_a_rows_own_source_when_it_fills_in_the_phase(monkeypatch):
    # resolve() rebuilds every attention row that has no phase of its own
    # (to fill in --phase/--mask from the command line) as a new
    # AttentionShape. That rebuild must carry the row's own source
    # through unchanged, the same as it already does for origin -- an
    # external suite row that takes its phase from the command line
    # (every row outside the paper table) must not lose its citation
    # the one time this rebuild happens.
    row = shapes.AttentionShape("ax-test", 1, 1, 128, 128, 64, "extra", source="arXiv:9999.00000")
    monkeypatch.setattr(shapes, "all_rows", lambda op: [row] if op == "attention" else [])
    resolved = shapes.resolve("attention", "ax-test", "fwd", False)
    assert resolved[0].source == "arXiv:9999.00000"


def test_resolve_explicit_and_dedup():
    rows = shapes.resolve("gemm", "GB1,GB1,1000x2000x3000")
    assert [r.id for r in rows] == ["GB1", "custom-1000x2000x3000"]
    assert (rows[1].M, rows[1].N, rows[1].K) == (1000, 2000, 3000)


@pytest.mark.parametrize("spec", ["", "GB99", "1x2", "axbxc"])
def test_resolve_rejects_unknown(spec):
    with pytest.raises(ValueError):
        shapes.resolve("gemm", spec)


# -- origin never reaches shape_key/case_id --

def test_shape_record_never_carries_origin():
    # shape_record() builds the record's "shape" field by naming exactly
    # which members it keeps (id, table, dims, and phase/causal/source
    # when they apply) -- not asdict(), which would have carried origin
    # straight through -- so two rows differing only in origin produce
    # the identical shape_record() dict.
    with_origin = shapes.GemmShape("GB1", 8192, 8192, 1024, "paper", origin={"run_id": "wl-1", "step": 7})
    without_origin = shapes.GemmShape("GB1", 8192, 8192, 1024, "paper", origin=None)
    rec_with, rec_without = shapes.shape_record(with_origin), shapes.shape_record(without_origin)
    assert rec_with == rec_without
    assert "origin" not in rec_with


def test_shape_record_carries_a_non_paper_tables_own_source():
    # shape_record() must read a row's own source field for any table,
    # not hardcode shapes.PAPER for table == "paper" and ignore every
    # other suite file's citation.
    row = shapes.GemmShape("gs1", 1024, 1024, 1024, "extra", source="arXiv:9999.00000")
    rec = shapes.shape_record(row)
    assert rec["source"] == "arXiv:9999.00000"


def test_shape_record_has_no_source_key_when_the_row_has_none():
    row = shapes.GemmShape("gs1", 1024, 1024, 1024, "extra", source=None)
    rec = shapes.shape_record(row)
    assert "source" not in rec


def test_shape_key_and_case_id_do_not_change_with_a_rows_origin():
    # The end-to-end proof: record.compute_shape_key/compute_case_id are
    # handed shape_record()'s dict (runner.py, migrate.py), which never
    # has an "origin" key to leak in the first place -- two otherwise
    # identical cases that only differ in which run_id a suite row's
    # origin names still get the same identity.
    record = load("record")
    with_origin = shapes.GemmShape("GB1", 8192, 8192, 1024, "paper", origin={"run_id": "wl-1"})
    without_origin = shapes.GemmShape("GB1", 8192, 8192, 1024, "paper", origin=None)
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    dist = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    assert (record.compute_shape_key("gemm", shapes.shape_record(with_origin), "bf16", layout)
           == record.compute_shape_key("gemm", shapes.shape_record(without_origin), "bf16", layout))
    assert (record.compute_case_id("gemm", shapes.shape_record(with_origin), "bf16", layout, dist)
           == record.compute_case_id("gemm", shapes.shape_record(without_origin), "bf16", layout, dist))


# -- PagedAttentionShape (Issue #184) --

PAGED_SMOKE = {r.id: r for r in shapes.PAGED_ATTENTION_TABLES["smoke"]}


def test_paged_attention_smoke_table_has_the_three_shipped_rows():
    assert set(PAGED_SMOKE) == {"PS1", "PS2", "PS3"}


def test_paged_attention_ps1_is_a_single_sequence_decode():
    r = PAGED_SMOKE["PS1"]
    assert (r.num_sequences, r.q_heads, r.kv_heads, r.D, r.block_size) == (1, 8, 2, 64, 16)
    assert r.causal is True
    assert r.sliding_window is None
    assert r.q_lens == (1,)
    assert r.kv_lens == (33,)


def test_paged_attention_ps2_is_a_mixed_prefill_and_decode_gqa_batch():
    r = PAGED_SMOKE["PS2"]
    assert r.num_sequences == 3
    assert (r.q_heads, r.kv_heads) == (8, 2)
    assert r.q_lens == (5, 1, 1)
    assert r.kv_lens == (5, 17, 40)


def test_paged_attention_ps3_has_a_sliding_window():
    r = PAGED_SMOKE["PS3"]
    assert r.sliding_window == 16
    assert r.q_heads == r.kv_heads == 4


def test_paged_attention_dims():
    r = PAGED_SMOKE["PS1"]
    assert r.dims() == {"num_sequences": 1, "q_heads": 8, "kv_heads": 2, "D": 64, "block_size": 16}


def test_paged_attention_flops_matches_paged_kv_paged_attention_flops():
    paged_kv = load("paged_kv")
    r = PAGED_SMOKE["PS2"]
    assert r.flops() == paged_kv.paged_attention_flops(
        list(r.q_lens), list(r.kv_lens), r.q_heads, r.D, r.causal, r.sliding_window)


def test_paged_attention_shape_record_carries_causal_window_and_seq_lens():
    row = shapes.PagedAttentionShape("PSX", 2, 4, 2, 32, 8, True, 16, (1, 3), (10, 12), "smoke")
    rec = shapes.shape_record(row)
    assert rec["causal"] is True
    assert rec["sliding_window"] == 16
    assert rec["seq_lens"] == {"q": [1, 3], "kv": [10, 12]}
    assert "phase" not in rec  # attention-only field; paged_attention has no phase/backward


def test_paged_attention_shape_record_never_carries_origin():
    with_origin = shapes.PagedAttentionShape(
        "PSX", 1, 1, 1, 32, 8, True, None, (1,), (1,), "smoke", origin={"run_id": "wl-1"})
    without_origin = shapes.PagedAttentionShape("PSX", 1, 1, 1, 32, 8, True, None, (1,), (1,), "smoke", origin=None)
    assert shapes.shape_record(with_origin) == shapes.shape_record(without_origin)
    assert "origin" not in shapes.shape_record(with_origin)


def test_paged_attention_resolve_by_row_id_and_table_name():
    assert [r.id for r in shapes.resolve("paged_attention", "PS1")] == ["PS1"]
    assert {r.id for r in shapes.resolve("paged_attention", "smoke")} == {"PS1", "PS2", "PS3"}


def test_paged_attention_resolve_rejects_an_explicit_dimensions_token():
    # Unlike gemm (MxNxK) and attention (BxHxSxD), paged_attention has no
    # inline shorthand: q_lens/kv_lens (one entry per sequence) have no
    # short form a single AxBxCxD-style token could hold. A token that
    # looks like one is still rejected as "unknown", the same as any
    # other token that is not a table name or a row ID.
    with pytest.raises(ValueError):
        shapes.resolve("paged_attention", "1x8x2x64x16")


def test_op_enum_includes_paged_attention():
    assert shapes.OPS == ("gemm", "attention", "paged_attention")
