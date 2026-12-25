"""Implementations, behind one interface (cuda backend).

An implementation turns a case (one shape, dtype, layout and input
distribution, with its input tensors) into a ``Prepared`` object:

- ``call()`` launches the kernel once and returns its result; this is what
  the timer repeats.
- ``outputs(result)`` maps a result to named tensors in a canonical layout
  (GEMM: ``c`` as M x N; attention: ``o`` or ``dq``, ``dk``, ``dv`` as
  B x H x S x D views) for the accuracy check.
- ``config(with_candidates)`` says which configuration ran and who chose it.
  The runner calls it right after the implementation's own warm-up, before
  any other implementation runs, because implementations can share one
  autotuner object (tutorial 09 with and without warp specialization) whose
  ``best_config`` and ``configs_timings`` describe only its latest run.

``autotuner()`` returns the Triton autotuner object of a tunable
implementation (None otherwise). The runner resets it at the start of every
case (``reset_autotuner``), so that each case is tuned on its own shape and
input distribution and its candidates are that case's, not those of an
earlier case with the same autotuning key.

``available(cc)`` returns None when the implementation can run in this
toolchain on a GPU of compute capability ``cc``, or the reason it cannot.
Implementations that are not available are left out of the default
selection; naming one explicitly gives a record with that reason as error.

A Neuron backend would add implementations (NKI kernels) in a module of its
own with the same interface.
"""

import json
import math
import os

from . import third_party

GEMM = "gemm"
ATTENTION = "attention"


def _jsonable(value):
    try:
        json.dumps(value, allow_nan=False)
        return True
    except (TypeError, ValueError):
        return False


def triton_config(cfg):
    """A Triton ``Config`` as a JSON object: its kwargs (block sizes, ...) and
    every other JSON-serialisable attribute (num_warps, num_stages, ...)."""
    if cfg is None:
        return None
    out = {}
    attrs = dict(getattr(cfg, "__dict__", {}))
    if not attrs and hasattr(cfg, "all_kwargs"):
        attrs = {k: v for k, v in cfg.all_kwargs().items() if k not in getattr(cfg, "kwargs", {})}
    for key, value in sorted(attrs.items()):
        if key in ("kwargs", "pre_hook", "post_hook"):
            continue
        if _jsonable(value):
            out[key] = value
    for key, value in sorted(getattr(cfg, "kwargs", {}).items()):
        out[key] = value if _jsonable(value) else repr(value)
    return out


def autotune_candidates(autotuner):
    """The autotuner's measured candidates, fastest first, or None. Triton's
    autotuner times each candidate with ``triton.testing.do_bench`` and keeps
    ``[median, p20, p80]`` in milliseconds."""
    timings = getattr(autotuner, "configs_timings", None)
    if not timings:
        return None
    rows = []
    for cfg, t in timings.items():
        values = list(t) if isinstance(t, (list, tuple)) else [t]
        values = [float(v) if math.isfinite(float(v)) else None for v in values]
        rows.append({"config": triton_config(cfg), "ms": values})
    rows.sort(key=lambda r: (r["ms"][0] is None, r["ms"][0] or 0.0))
    return rows


def reset_autotuner(autotuner):
    """Forget what a Triton autotuner chose before: its in-memory cache of
    choices, its last choice and timings, and its on-disk cache of choices
    (the next call then tunes again)."""
    if autotuner is None:
        return
    cache = getattr(autotuner, "cache", None)
    if isinstance(cache, dict):
        cache.clear()
    for attr in ("configs_timings", "best_config"):
        if hasattr(autotuner, attr):
            setattr(autotuner, attr, None)
    if getattr(autotuner, "cache_results", False):
        autotuner.cache_results = False


def _autotune_config(autotuner, with_candidates):
    out = {"source": "autotune", "values": triton_config(getattr(autotuner, "best_config", None))}
    if with_candidates:
        out["candidates"] = autotune_candidates(autotuner)
    return out


def _matmul_flags():
    import torch

    m = torch.backends.cuda.matmul
    return {
        "allow_tf32": bool(m.allow_tf32),
        "allow_fp16_reduced_precision_reduction": bool(m.allow_fp16_reduced_precision_reduction),
        "allow_bf16_reduced_precision_reduction": bool(m.allow_bf16_reduced_precision_reduction),
    }


class Prepared:
    def __init__(self, call, outputs, config, impl_source=None, notes=None):
        self.call = call
        self.outputs = outputs
        self.config = config
        self.impl_source = impl_source
        self.notes = notes or {}


class Impl:
    name = ""
    op = ""
    tunable = False
    summary = ""
    # Who chooses the configuration (record.CONFIG_SOURCES).
    config_source = "internal"

    def available(self, cc):
        return None

    def autotuner(self):
        """The autotuner object this implementation's kernel runs through, or
        None; only called when ``available`` returned None."""
        return None

    def prepare(self, case):
        raise NotImplementedError


def _need_cc(cc, minimum=None, majors=None):
    if minimum is not None and tuple(cc) < tuple(minimum):
        return f"needs compute capability {minimum[0]}.{minimum[1]} or newer, this GPU is {cc[0]}.{cc[1]}"
    if majors is not None and cc[0] not in majors:
        listed = ", ".join(f"{m}.x" for m in majors)
        return f"runs on compute capability {listed} only, this GPU is {cc[0]}.{cc[1]}"
    return None


def _try_import(statement):
    try:
        exec(statement, {})  # noqa: S102 - fixed import statements from this module
        return None
    except Exception as e:  # noqa: BLE001
        return f"not available in this toolchain: {e!r}"[:300]


def _third_party_missing(name):
    try:
        row = third_party.pin(name)
    except (OSError, KeyError) as e:
        return f"third-party source {name} not found: {e!r}"
    path = os.path.join(third_party.directory(), row["file"])
    if not os.path.exists(path):
        return f"third-party source {name} not found at {path}"
    return None


# --------------------------------------------------------------------- GEMM

class CuBLAS(Impl):
    name, op, config_source = "cublas", GEMM, "library"
    summary = "torch.matmul (cuBLAS / cuBLASLt)"

    def prepare(self, case):
        import torch

        a, b = case.a, case.b_kn
        return Prepared(lambda: torch.matmul(a, b), lambda c: {"c": c},
                        lambda _w=False: {"source": "library", "values": _matmul_flags()})


class TritonPlain(Impl):
    name, op, tunable, config_source = "triton", GEMM, True, "autotune"
    summary = "plain Triton kernel of this package (no TMA, no warp specialization), autotuned"

    def available(self, cc):
        return _try_import("import triton") or _need_cc(cc, minimum=(8, 0))

    def autotuner(self):
        from . import triton_kernels

        return triton_kernels.plain_matmul_kernel

    def prepare(self, case):
        from . import triton_kernels

        a, b = case.a, case.b_kn
        return Prepared(lambda: triton_kernels.plain_matmul(a, b), lambda c: {"c": c},
                        lambda w=False: _autotune_config(triton_kernels.plain_matmul_kernel, w))


class Triton09(Impl):
    op, tunable, config_source = GEMM, True, "autotune"

    def __init__(self, warp_specialize):
        self.warp_specialize = warp_specialize
        self.name = "triton-09-tma-persistent" + ("-ws" if warp_specialize else "")
        self.summary = ("Triton tutorial 09, matmul_tma_persistent"
                        + (" with warp specialization" if warp_specialize else "") + ", autotuned")

    def available(self, cc):
        return (_try_import("from triton.tools.tensor_descriptor import TensorDescriptor")
                or _third_party_missing("triton-tutorial-09") or _need_cc(cc, minimum=(9, 0)))

    def autotuner(self):
        return third_party.load("triton-tutorial-09")[0].matmul_kernel_tma_persistent

    def prepare(self, case):
        import torch
        import triton

        if case.b_layout != "nk":
            raise ValueError("matmul_tma_persistent takes B stored as N x K (row-major); run with --layout nk")
        m, source = third_party.load("triton-tutorial-09")
        triton.set_allocator(lambda size, align, stream: torch.empty(size, dtype=torch.int8, device="cuda"))
        a, b, ws = case.a, case.b, self.warp_specialize
        return Prepared(lambda: m.matmul_tma_persistent(a, b, ws), lambda c: {"c": c},
                        lambda w=False: _autotune_config(m.matmul_kernel_tma_persistent, w), source)


class TLXGemm(Impl):
    op = GEMM

    def __init__(self, heuristic):
        self.heuristic = heuristic
        self.tunable = not heuristic
        self.config_source = "heuristic" if heuristic else "autotune"
        self.name = "tlx-heuristic" if heuristic else "tlx-autotune"
        self.summary = ("TLX Blackwell GEMM tutorial, " + ("its built-in shape heuristic config"
                        if heuristic else "Triton autotuning over its config space"))

    def available(self, cc):
        return (_try_import("import triton.language.extra.tlx")
                or _third_party_missing("tlx-gemm") or _need_cc(cc, majors=(10,)))

    def autotuner(self):
        return None if self.heuristic else third_party.load("tlx-gemm")[0].matmul_kernel_tma_ws_blackwell

    def prepare(self, case):
        m, source = third_party.load("tlx-gemm")
        a, b = case.a, case.b_kn
        if self.heuristic:
            M, N, K = case.shape.M, case.shape.N, case.shape.K
            cfg = m.get_heuristic_config(M, N, K, m._get_num_sms())
            if cfg is None:
                raise ValueError("the tutorial's heuristic has no config for this shape "
                                 "(its matmul would fall back to autotuning); see tlx-autotune")
            recorded = {k: (v if _jsonable(v) else repr(v)) for k, v in cfg.items() if k != "pre_hook"}
            # matmul() pops keys from the dict it is given, so each call gets a copy.
            return Prepared(lambda: m.matmul(a, b, config=dict(cfg)), lambda c: {"c": c},
                            lambda _w=False: {"source": "heuristic", "values": recorded}, source)
        os.environ["TLX_GEMM_USE_HEURISTIC"] = "0"
        return Prepared(lambda: m.matmul(a, b), lambda c: {"c": c},
                        lambda w=False: _autotune_config(m.matmul_kernel_tma_ws_blackwell, w), source)


# ---------------------------------------------------------------- attention

def _attention_prepared(case, forward, config, source=None):
    """Wrap a forward function of BHSD views into a Prepared for the case's
    phase. ``forward(qh, kh, vh)`` returns the output as a BHSD view."""
    import torch

    qh, kh, vh = case.qh, case.kh, case.vh
    if case.shape.phase == "fwd":
        def call():
            with torch.no_grad():
                return forward(qh, kh, vh)
        return Prepared(call, lambda o: {"o": o}, config, source)

    with torch.enable_grad():
        o = forward(qh, kh, vh)
    do = case.grad_output
    leaves = (case.q, case.k, case.v)

    def call():
        return torch.autograd.grad(o, leaves, do, retain_graph=True)

    def outputs(grads):
        return {name: case.to_bhsd(g) for name, g in zip(("dq", "dk", "dv"), grads)}

    return Prepared(call, outputs, config, source)


class SDPA(Impl):
    op, config_source = ATTENTION, "library"

    def __init__(self, backend):
        self.backend = backend
        self.name = "sdpa-" + backend
        self.summary = f"torch scaled_dot_product_attention restricted to the {backend} backend"

    def available(self, cc):
        import torch

        if self.backend == "cudnn" and not torch.backends.cudnn.is_available():
            return "cuDNN is not available in this PyTorch build"
        return _need_cc(cc, minimum=(8, 0))

    def prepare(self, case):
        import torch
        from torch.nn.attention import SDPBackend, sdpa_kernel

        backend = SDPBackend.CUDNN_ATTENTION if self.backend == "cudnn" else SDPBackend.FLASH_ATTENTION
        causal, scale = case.shape.causal, case.scale

        def forward(q, k, v):
            with sdpa_kernel([backend]):
                return torch.nn.functional.scaled_dot_product_attention(q, k, v, is_causal=causal, scale=scale)

        return _attention_prepared(case, forward, lambda _w=False: {"source": "library", "values": None})


class FA4(Impl):
    name, op = "fa4", ATTENTION
    summary = "FlashAttention 4 (flash_attn.cute.flash_attn_func, CuTe DSL)"

    def available(self, cc):
        return _try_import("from flash_attn.cute import flash_attn_func") or _need_cc(cc, majors=(9, 10))

    def prepare(self, case):
        from flash_attn.cute import flash_attn_func

        causal, scale = case.shape.causal, case.scale

        def forward(q, k, v):
            # flash_attn_func takes B x S x H x D; the BHSD views are transposed back.
            o = flash_attn_func(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2),
                                softmax_scale=scale, causal=causal)
            o = o[0] if isinstance(o, tuple) else o
            return o.transpose(1, 2)

        return _attention_prepared(case, forward, lambda _w=False: {"source": "internal", "values": None})


class TLXAttention(Impl):
    name, op = "tlx", ATTENTION
    summary = "TLX Blackwell attention tutorial (warp-specialized, pipelined, persistent)"

    def available(self, cc):
        return (_try_import("import triton.language.extra.tlx")
                or _third_party_missing("tlx-attention") or _need_cc(cc, majors=(10,)))

    def prepare(self, case):
        m, source = third_party.load("tlx-attention")
        causal, scale = case.shape.causal, case.scale

        def forward(q, k, v):
            return m.attention(q, k, v, scale, causal)

        return _attention_prepared(case, forward, lambda _w=False: {"source": "internal", "values": None}, source)


REGISTRY = [
    CuBLAS(), TritonPlain(), Triton09(False), Triton09(True), TLXGemm(True), TLXGemm(False),
    SDPA("cudnn"), SDPA("flash"), FA4(), TLXAttention(),
]


def for_op(op):
    return [i for i in REGISTRY if i.op == op]


def by_name(op, name):
    for impl in for_op(op):
        if impl.name == name:
            return impl
    names = ", ".join(i.name for i in for_op(op))
    raise KeyError(f"unknown {op} implementation {name!r}; known: {names}")


# -------------------------------------------------------------------- cases

class GemmCase:
    """A (M, K) row-major and B stored as ``nk`` (N x K row-major, handed to
    implementations that take K x N as a transposed view) or ``kn`` (K x N
    row-major)."""

    def __init__(self, shape, dtype, b_layout, dist, seed):
        import torch

        from .inputs import fill

        if b_layout not in ("nk", "kn"):
            raise ValueError("layout must be nk or kn")
        self.shape, self.dtype, self.b_layout = shape, dtype, b_layout
        g = torch.Generator(device="cuda")
        g.manual_seed(seed)
        M, N, K = shape.M, shape.N, shape.K
        self.a = fill((M, K), dtype, dist, g)
        self.b = fill((N, K) if b_layout == "nk" else (K, N), dtype, dist, g)
        self.b_kn = self.b.t() if b_layout == "nk" else self.b

    def layout(self):
        return {
            "a": {"stored": "MK", "shape": list(self.a.shape), "stride": list(self.a.stride())},
            "b": {"stored": self.b_layout.upper(), "shape": list(self.b.shape), "stride": list(self.b.stride())},
            "c": "MN: an M x N output allocated by each implementation (see outputs)",
        }


class AttentionCase:
    """Q, K, V stored as ``bshd`` (B x S x H x D) or ``bhsd`` (B x H x S x D),
    handed to implementations as B x H x S x D views (``qh``...)."""

    def __init__(self, shape, dtype, storage, dist, seed):
        import torch

        from .inputs import fill

        if storage not in ("bshd", "bhsd"):
            raise ValueError("attention layout must be bshd or bhsd")
        if shape.causal and shape.S_q != shape.S_kv:
            raise ValueError("causal attention with S_q != S_kv is not run: the implementations "
                             "align the causal mask differently (top-left or bottom-right)")
        self.shape, self.dtype, self.storage = shape, dtype, storage
        self.scale = shape.D ** -0.5
        g = torch.Generator(device="cuda")
        g.manual_seed(seed)
        B, H, D = shape.B, shape.H, shape.D

        def make(s):
            dims = (B, s, H, D) if storage == "bshd" else (B, H, s, D)
            t = fill(dims, dtype, dist, g)
            t.requires_grad_(shape.phase == "bwd")
            return t

        self.q, self.k, self.v = make(shape.S_q), make(shape.S_kv), make(shape.S_kv)
        self.qh, self.kh, self.vh = (self.to_bhsd(t) for t in (self.q, self.k, self.v))
        self.grad_output = fill((B, H, shape.S_q, D), dtype, dist, g) if shape.phase == "bwd" else None

    def to_bhsd(self, t):
        return t.transpose(1, 2) if self.storage == "bshd" else t

    def layout(self):
        return {
            "storage": self.storage.upper(),
            "q": {"shape": list(self.q.shape), "stride": list(self.q.stride())},
            "k": {"shape": list(self.k.shape), "stride": list(self.k.stride())},
            "v": {"shape": list(self.v.shape), "stride": list(self.v.stride())},
            "grad_output": None if self.grad_output is None else "B x H x S_q x D contiguous",
        }
