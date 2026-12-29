"""A plain Triton GEMM: one program per output tile, no TMA, no warp
specialization, no persistent scheduling, autotuned over block sizes. It is
the baseline of what a straightforward Triton kernel reaches on a GPU, and
it runs on every GPU Triton supports (compute capability 8.0 and newer).
Inputs of any strides; fp32 accumulation; the output has the input dtype.

The search space (``CONFIGS``) can be replaced from outside, without
editing this file, by pointing ``KERNEL_BENCH_TRITON_CONFIGS`` at a JSON
file holding a list of objects like
``{"BM": 128, "BN": 256, "BK": 64, "G": 8, "num_stages": 4, "num_warps": 8}``
(``BM``/``BN``/``BK``/``G`` are this kernel's own meta-parameters, required
in every row). Only the small, fixed set of ``triton.Config`` constructor
keywords this module knows by name (``num_warps``, ``num_stages``,
``num_ctas``, ``maxnreg``, ``ir_override``) is pulled out for the
constructor; every *other* key -- including a typo such as ``num_warp`` --
goes into the kernel's own meta-parameter dict unchanged, the same place
``BM``/``BN``/``BK``/``G`` do, since this module does not otherwise know
the kernel's meta-parameter names. A typo there is not rejected here; it
becomes an extra, unused meta-parameter (Triton itself may then raise when
the kernel needs it, or silently ignore it if the kernel does not).
This repository's other tunable kernels (Triton tutorial 09, TLX) are
pinned, hash-checked third-party files (``third_party/sources.tsv``) that
are deliberately not modified, so their search spaces are fixed and are
out of scope for this. Unset (the default): behavior is unchanged from
before this existed."""

import json
import os

import torch
import triton
import triton.language as tl

_CONFIG_CTOR_KEYS = ("num_warps", "num_stages", "num_ctas", "maxnreg", "ir_override")
_DEFAULT_CONFIGS = [
    triton.Config({"BM": bm, "BN": bn, "BK": bk, "G": 8}, num_stages=s, num_warps=w)
    for bm, bn in ((128, 256), (256, 128), (128, 128), (128, 64), (64, 128))
    for bk in (64, 128)
    for s in (3, 4)
    for w in (4, 8)
]


def _configs_from_env():
    path = os.environ.get("KERNEL_BENCH_TRITON_CONFIGS")
    if not path:
        return _DEFAULT_CONFIGS
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    except OSError as e:
        raise ValueError(f"KERNEL_BENCH_TRITON_CONFIGS={path!r}: {e}") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"KERNEL_BENCH_TRITON_CONFIGS={path!r}: not valid JSON ({e})") from e
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"KERNEL_BENCH_TRITON_CONFIGS={path!r} must be a JSON list of at least one config")
    return [_config_from_row(path, i, row) for i, row in enumerate(rows)]


def _config_from_row(path, i, row):
    if not isinstance(row, dict) or not {"BM", "BN", "BK", "G"} <= set(row):
        raise ValueError(f"KERNEL_BENCH_TRITON_CONFIGS={path!r}: row {i} needs BM, BN, BK and G")
    ctor = {k: v for k, v in row.items() if k in _CONFIG_CTOR_KEYS}
    kwargs = {k: v for k, v in row.items() if k not in _CONFIG_CTOR_KEYS}
    return triton.Config(kwargs, **ctor)


CONFIGS = _configs_from_env()


@triton.autotune(configs=CONFIGS, key=["M", "N", "K"])
@triton.jit
def plain_matmul_kernel(a_ptr, b_ptr, c_ptr, M, N, K,
                        stride_am, stride_ak, stride_bk, stride_bn, stride_cm, stride_cn,
                        BM: tl.constexpr, BN: tl.constexpr, BK: tl.constexpr, G: tl.constexpr):
    pid = tl.program_id(0)
    num_pid_m = tl.cdiv(M, BM)
    num_pid_n = tl.cdiv(N, BN)
    per_group = G * num_pid_n
    first_m = (pid // per_group) * G
    group_size = min(num_pid_m - first_m, G)
    pid_m = first_m + (pid % per_group) % group_size
    pid_n = (pid % per_group) // group_size
    offs_m = (pid_m * BM + tl.arange(0, BM)) % M
    offs_n = (pid_n * BN + tl.arange(0, BN)) % N
    offs_k = tl.arange(0, BK)
    a_ptrs = a_ptr + offs_m[:, None] * stride_am + offs_k[None, :] * stride_ak
    b_ptrs = b_ptr + offs_k[:, None] * stride_bk + offs_n[None, :] * stride_bn
    acc = tl.zeros((BM, BN), dtype=tl.float32)
    for k in range(0, tl.cdiv(K, BK)):
        a = tl.load(a_ptrs, mask=offs_k[None, :] < K - k * BK, other=0.0)
        b = tl.load(b_ptrs, mask=offs_k[:, None] < K - k * BK, other=0.0)
        acc = tl.dot(a, b, acc)
        a_ptrs += BK * stride_ak
        b_ptrs += BK * stride_bk
    offs_cm = pid_m * BM + tl.arange(0, BM)
    offs_cn = pid_n * BN + tl.arange(0, BN)
    c_ptrs = c_ptr + offs_cm[:, None] * stride_cm + offs_cn[None, :] * stride_cn
    tl.store(c_ptrs, acc.to(c_ptr.dtype.element_ty), mask=(offs_cm[:, None] < M) & (offs_cn[None, :] < N))


def plain_matmul(a, b):
    """C = A @ B for A (M, K) and B (K, N), any strides."""
    M, K = a.shape
    N = b.shape[1]
    c = torch.empty((M, N), device=a.device, dtype=a.dtype)

    def grid(meta):
        return (triton.cdiv(M, meta["BM"]) * triton.cdiv(N, meta["BN"]),)

    plain_matmul_kernel[grid](a, b, c, M, N, K,
                              a.stride(0), a.stride(1), b.stride(0), b.stride(1), c.stride(0), c.stride(1))
    return c
