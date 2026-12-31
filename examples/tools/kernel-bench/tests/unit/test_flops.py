"""FLOP counts: GEMM 2*M*N*K; attention forward 4*B*H*S*S*D, causal half
of that, backward 2.5 times the forward, exact in integers."""

import pytest

from conftest import load

shapes = load("shapes")


@pytest.mark.parametrize("m,n,k", [(1, 1, 1), (8192, 8192, 1024), (442368, 448, 192), (2304, 1024, 65536)])
def test_gemm(m, n, k):
    assert shapes.gemm_flops(m, n, k) == 2 * m * n * k


ATTN = [(4, 48, s, 128) for s in (1024, 2048, 4096, 8192, 16384)] + [(1, 1, 3, 2)]


@pytest.mark.parametrize("b,h,s,d", ATTN)
def test_attention_forward(b, h, s, d):
    assert shapes.attention_flops(b, h, s, s, d, False, "fwd") == 4 * b * h * s * s * d


@pytest.mark.parametrize("b,h,s,d", ATTN)
def test_attention_forward_causal_is_half(b, h, s, d):
    assert shapes.attention_flops(b, h, s, s, d, True, "fwd") == 2 * b * h * s * s * d


@pytest.mark.parametrize("causal", [False, True])
@pytest.mark.parametrize("b,h,s,d", ATTN)
def test_attention_backward_is_2_5x_forward(b, h, s, d, causal):
    fwd = shapes.attention_flops(b, h, s, s, d, causal, "fwd")
    bwd = shapes.attention_flops(b, h, s, s, d, causal, "bwd")
    assert 2 * bwd == 5 * fwd


def test_unknown_phase_is_rejected():
    with pytest.raises(ValueError):
        shapes.attention_flops(1, 1, 1, 1, 1, False, "both")
