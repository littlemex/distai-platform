"""Shape tables: GB1-GB16 of the TLX paper (arXiv:2605.10905) Table 3, and
the attention table B=4, H=48, D=128, S in 1024..16384."""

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
PAPER_ATTENTION = {(4, 48, s, 128) for s in (1024, 2048, 4096, 8192, 16384)}


def as_tuple(entry, keys):
    if isinstance(entry, dict):
        lower = {str(k).lower(): v for k, v in entry.items()}
        return tuple(int(lower[k.lower()]) for k in keys)
    if all(hasattr(entry, k) for k in keys):
        return tuple(int(getattr(entry, k)) for k in keys)
    return tuple(int(v) for v in entry)


@pytest.mark.parametrize("name", sorted(PAPER_GEMM, key=lambda n: int(n[2:])))
def test_gemm_shape(name):
    assert name in shapes.GEMM_SHAPES, f"{name} missing from GEMM_SHAPES"
    assert as_tuple(shapes.GEMM_SHAPES[name], ("M", "N", "K")) == PAPER_GEMM[name]


def test_no_other_gb_names():
    gb = {n for n in shapes.GEMM_SHAPES if str(n).upper().startswith("GB")}
    assert gb == set(PAPER_GEMM), f"unexpected GB names: {sorted(gb - set(PAPER_GEMM))}"


def test_attention_table():
    table = shapes.ATTENTION_SHAPES
    entries = list(table.values()) if isinstance(table, dict) else list(table)
    got = [as_tuple(e, ("B", "H", "S", "D")) for e in entries]
    assert len(got) == len(set(got)), "duplicate attention shapes"
    assert set(got) == PAPER_ATTENTION
