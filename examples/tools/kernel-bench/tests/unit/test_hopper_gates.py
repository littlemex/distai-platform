"""The two TLX Hopper implementations refuse, with a reason, the cases their
pinned tutorials cannot run or cannot be compared on, before compiling
anything: B as a transposed view and non-float16 inputs for the GEMM, a head
dimension below the tutorial config's BLOCK_N, a non-contiguous layout and a
backward sequence length that is not a multiple of 128 for attention. Runs
with fakes for torch and the third-party module."""

import contextlib
import sys
import types
from types import SimpleNamespace

import pytest

from kernel_bench.backends.cuda import impls


@pytest.fixture
def fake_torch(monkeypatch):
    torch = types.ModuleType("torch")
    torch.float16, torch.bfloat16 = "float16", "bfloat16"
    torch.no_grad = contextlib.nullcontext
    monkeypatch.setitem(sys.modules, "torch", torch)
    return torch


@pytest.fixture
def fake_tutorials(monkeypatch):
    gemm_cfg = SimpleNamespace(kwargs={"BLOCK_SIZE_M": 128, "BLOCK_SIZE_N": 256}, num_warps=8, num_stages=3)
    gemm = SimpleNamespace(matmul_kernel_pipelined_hopper=SimpleNamespace(configs=[gemm_cfg]),
                           matmul=lambda a, b: "c")
    attn = SimpleNamespace(configs=[SimpleNamespace(kwargs={"BLOCK_M": 128, "BLOCK_N": 128})],
                           attention=lambda q, k, v, scale, causal: "o")
    modules = {"tlx-hopper-gemm": gemm, "tlx-hopper-attention": attn}
    monkeypatch.setattr(impls.third_party, "load", lambda name: (modules[name], {"name": name}))
    return modules


def gemm_case(dtype, b_layout):
    return SimpleNamespace(dtype=dtype, b_layout=b_layout, a="a", b_kn="b")


def attention_case(storage, D=128, S=1024, phase="fwd"):
    shape = SimpleNamespace(D=D, S_q=S, phase=phase, causal=False)
    return SimpleNamespace(storage=storage, shape=shape, scale=1.0, qh="q", kh="k", vh="v")


def test_hopper_gemm_runs_fp16_with_b_stored_k_by_n(fake_torch, fake_tutorials):
    p = impls.TLXHopperGemm().prepare(gemm_case(fake_torch.float16, "kn"))
    assert p.call() == "c"
    assert p.config()["source"] == "internal"
    assert p.config()["values"]["kwargs"]["BLOCK_SIZE_N"] == 256


@pytest.mark.parametrize("dtype,layout,needle", [
    ("bfloat16", "kn", "--dtype fp16"),
    ("float16", "nk", "--layout kn"),
])
def test_hopper_gemm_refuses_what_it_cannot_run_or_compare(fake_torch, fake_tutorials, dtype, layout, needle):
    with pytest.raises(ValueError, match=needle):
        impls.TLXHopperGemm().prepare(gemm_case(dtype, layout))


def test_hopper_attention_runs_bhsd_d128(fake_torch, fake_tutorials):
    p = impls.TLXHopperAttention().prepare(attention_case("bhsd"))
    assert p.call() == "o"


@pytest.mark.parametrize("case,needle", [
    (attention_case("bshd"), "--attn-layout bhsd"),
    (attention_case("bhsd", D=64), "BLOCK_N=128"),
    (attention_case("bhsd", S=3000, phase="bwd"), "multiple of 128"),
])
def test_hopper_attention_refuses_what_it_cannot_run(fake_tutorials, case, needle):
    with pytest.raises(ValueError, match=needle):
        impls.TLXHopperAttention().prepare(case)


def test_hopper_implementations_run_on_compute_capability_9_only(monkeypatch):
    monkeypatch.setattr(impls, "_try_import", lambda statement: None)
    monkeypatch.setattr(impls, "_third_party_missing", lambda name: None)
    for impl in (impls.TLXHopperGemm(), impls.TLXHopperAttention()):
        assert impl.name == "tlx-hopper"
        assert impl.available((9, 0)) is None
        for cc in ((8, 9), (10, 0)):
            assert "9.x" in impl.available(cc)


def test_inductor_and_inductor_tlx_are_not_measured_in_one_process(monkeypatch):
    """The first of the two prepared in a process wins; the other refuses
    before compiling anything (no torch needed to see it)."""
    monkeypatch.setattr(impls, "_INDUCTOR_IMPLS_RUN", {"inductor"})
    with pytest.raises(ValueError, match="separate runs"):
        impls.Inductor(True).prepare(SimpleNamespace())
    monkeypatch.setattr(impls, "_INDUCTOR_IMPLS_RUN", {"inductor-tlx"})
    with pytest.raises(ValueError, match="separate runs"):
        impls.Inductor(False).prepare(SimpleNamespace())


def test_a_run_without_impl_takes_neither_inductor_implementation(monkeypatch):
    from kernel_bench import runner
    from kernel_bench.backends import cuda as cuda_backend
    for impl in impls.REGISTRY:
        monkeypatch.setattr(type(impl), "available", lambda self, cc: None)
    names = {i.name for i in runner.select(cuda_backend.BACKEND, "gemm", None, "bench", (9, 0))}
    assert "inductor" not in names and "inductor-tlx" not in names
    assert "cublas" in names
    named = runner.select(cuda_backend.BACKEND, "gemm", ["inductor-tlx"], "bench", (9, 0))
    assert [i.name for i in named] == ["inductor-tlx"]
