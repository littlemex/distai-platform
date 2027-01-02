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

import itertools
import json
import math
import os
import re

from ... import third_party
from ...implementation import Impl, Prepared  # noqa: F401 -- re-exported; see implementation.py
from ...paged_kv import assign_blocks, positions_for_sequence, total_blocks

GEMM = "gemm"
ATTENTION = "attention"
PAGED_ATTENTION = "paged_attention"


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


def _stash_original_configs(autotuner):
    """The first time anything here touches ``autotuner.configs``, keep the
    pristine list it started with, so a later ``reset_autotuner`` can put
    the *full* search space back, no matter how many times
    ``use_cached_config`` or ``pin_config`` have narrowed it since."""
    if not hasattr(autotuner, "_kernel_bench_original_configs") and hasattr(autotuner, "configs"):
        autotuner._kernel_bench_original_configs = autotuner.configs


def reset_autotuner(autotuner):
    """Forget what a Triton autotuner chose before: its in-memory cache of
    choices, its last choice and timings, its on-disk cache of choices (the
    next call then tunes again), and a narrowed candidate list left by
    ``use_cached_config``/``pin_config`` (restored to the full search space
    it started with). Always the first thing done to an autotuner at the
    start of a case, including on the fallback path of
    ``use_cached_config``, so a case that is not a cache hit is tuned over
    the *full* space, never a single leftover candidate from an earlier
    case or implementation that happens to share this autotuner object
    (``impls.py`` module docstring)."""
    if autotuner is None:
        return
    _stash_original_configs(autotuner)
    original = getattr(autotuner, "_kernel_bench_original_configs", None)
    if original is not None and hasattr(autotuner, "configs"):
        autotuner.configs = original
    cache = getattr(autotuner, "cache", None)
    if isinstance(cache, dict):
        cache.clear()
    for attr in ("configs_timings", "best_config"):
        if hasattr(autotuner, attr):
            setattr(autotuner, attr, None)
    if getattr(autotuner, "cache_results", False):
        autotuner.cache_results = False
    # Also forget any disk-cache hit/miss a *previous* case or a *previous*
    # implementation sharing this autotuner recorded: a store hit returns
    # before ``enable_triton_disk_cache`` runs again this case (the store
    # already answered; Triton's own cache has nothing to add), so without
    # this a stale flag from whichever implementation last checked the
    # disk cache would otherwise leak into this implementation's or this
    # case's record.
    if hasattr(autotuner, "_kernel_bench_last_disk_cache_hit"):
        autotuner._kernel_bench_last_disk_cache_hit = None


def _json_normalize(d):
    """Round ``d`` through JSON so that two configs compare equal by value
    (e.g. a stored ``8`` and a live ``8`` that differ in Python type after a
    JSON round trip) rather than by identity or Python type."""
    return json.loads(json.dumps(d, sort_keys=True, allow_nan=False))


def use_cached_config(autotuner, stored_cfg):
    """Make ``autotuner`` run ``stored_cfg`` (as serialized by
    ``triton_config``) with no benchmarking, by narrowing its candidate list
    to the matching *original* ``Config`` object from its own search space,
    not a reconstructed one: Triton's ``Autotuner.run()`` only touches its
    cache, its disk cache and ``do_bench`` when ``len(self.configs) > 1``;
    with exactly one config it runs that config directly and still sets
    ``best_config`` (see autotuner.py, the branch ``else: config =
    self.configs[0]``), so the existing ``_autotune_config`` plumbing needs
    no change. Matching against the live list, instead of rebuilding a
    ``Config`` from the stored dict, keeps attributes ``triton_config``
    cannot serialize (``pre_hook``, ``post_hook``) exactly as the kernel's
    own search space defines them, and makes a config the kernel's current
    search space no longer has a clean miss rather than a fabricated
    config a newer or changed kernel never offered.

    Returns ``True`` on a match (candidates narrowed to one, the in-memory
    cache and the previous choice cleared) or ``False`` when nothing
    matched (nothing is changed; the caller must still call
    ``reset_autotuner`` to run a full autotune as a fallback)."""
    _stash_original_configs(autotuner)
    original = getattr(autotuner, "_kernel_bench_original_configs", None) or []
    try:
        target = _json_normalize(stored_cfg)
        match = next((c for c in original if _json_normalize(triton_config(c)) == target), None)
    except (TypeError, ValueError):
        match = None
    if match is None:
        return False
    autotuner.configs = [match]
    cache = getattr(autotuner, "cache", None)
    if isinstance(cache, dict):
        cache.clear()
    for attr in ("configs_timings", "best_config"):
        if hasattr(autotuner, attr):
            setattr(autotuner, attr, None)
    return True


def enable_triton_disk_cache(autotuner):
    """Opt ``autotuner`` into Triton's own on-disk autotune cache for this
    case (``TRITON_CACHE_AUTOTUNING`` / ``TRITON_CACHE_DIR``; see README,
    "Reusing a tuned configuration"), instead of the full reset
    ``reset_autotuner`` does. Clears the in-memory choice so this case still
    looks itself up by its own key, but leaves ``cache_results`` set so
    Triton's ``check_disk_cache`` (not reimplemented here) may serve that
    lookup from disk. Wraps that one bound method, once, to record its
    return value (a hit or a miss) on the instance, without deriving
    Triton's own cache key ourselves; the wrapper is harmless when the
    installed Triton has no such method (nothing is wrapped, and
    ``last_disk_cache_hit`` stays unset, read by the caller as ``None``)."""
    if autotuner is None:
        return
    if not getattr(autotuner, "_kernel_bench_disk_cache_wrapped", False):
        original = getattr(autotuner, "check_disk_cache", None)
        if callable(original):
            def wrapped(*args, **kwargs):
                hit = original(*args, **kwargs)
                autotuner._kernel_bench_last_disk_cache_hit = hit
                return hit
            autotuner.check_disk_cache = wrapped
        autotuner._kernel_bench_disk_cache_wrapped = True
    autotuner._kernel_bench_last_disk_cache_hit = None
    autotuner.cache_results = True
    cache = getattr(autotuner, "cache", None)
    if isinstance(cache, dict):
        cache.clear()
    for attr in ("configs_timings", "best_config"):
        if hasattr(autotuner, attr):
            setattr(autotuner, attr, None)


def last_disk_cache_hit(autotuner):
    return getattr(autotuner, "_kernel_bench_last_disk_cache_hit", None) if autotuner is not None else None


def pin_config(autotuner, chosen, call):
    """Wrap ``call`` so that every invocation, not just the first, runs
    ``autotuner`` narrowed to ``chosen`` right before launching the kernel.

    Warm-up sets up an autotuner once per implementation, but the timed
    rounds run later, interleaved across every implementation in the case
    (``timing.interleaved``). Two implementations can share one Triton
    autotuner object (tutorial 09 with and without warp specialization);
    without this, whichever implementation's own warm-up or cache lookup
    ran *last* leaves ``autotuner.configs`` pointed at its config, so the
    other implementation's timed calls would silently run that config too,
    or (on a miss) retune mid-measurement when its narrowed cache is
    cleared by the next implementation's reset. Re-pinning on every call
    makes a cache hit and a fresh autotune (``len(configs) == 1`` either
    way, see ``use_cached_config``) take the same cheap path each time, so
    this is harmless even for an autotuner no other implementation shares.

    ``chosen`` is the ``Config`` object this implementation already
    resolved for itself this case (``autotuner.best_config`` right after
    its own warm-up); the full search space it started with must already
    be stashed (``reset_autotuner``/``use_cached_config`` do this), so nothing
    here can lose it for the next case. A ``None`` autotuner or a ``None``
    chosen config (warm-up never got a config) is a no-op: ``call`` runs
    unmodified."""
    if autotuner is None or chosen is None:
        return call

    def pinned():
        autotuner.configs = [chosen]
        return call()

    return pinned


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


class TLXHopperGemm(Impl):
    name, op, config_source = "tlx-hopper", GEMM, "internal"
    summary = ("TLX Hopper GEMM tutorial (asynchronous copies into a multi-buffered shared-memory "
               "pipeline, asynchronous wgmma), its one built-in config; float16 and B stored as K x N only")

    def available(self, cc):
        return (_try_import("import triton.language.extra.tlx")
                or _third_party_missing("tlx-hopper-gemm") or _need_cc(cc, majors=(9,)))

    def prepare(self, case):
        import torch

        if case.b_layout != "kn":
            raise ValueError("the TLX Hopper GEMM tutorial does not compile with B as a transposed view; "
                             "run with --layout kn")
        if case.dtype != torch.float16:
            # Its C is float16 whatever the inputs are; with bf16 inputs the
            # accuracy check would compare a float16 result against a bf16
            # rounding floor and report an error about 8x below the others.
            raise ValueError("the TLX Hopper GEMM tutorial writes a float16 C; run with --dtype fp16")
        m, source = third_party.load("tlx-hopper-gemm")
        a, b = case.a, case.b_kn
        (cfg,) = m.matmul_kernel_pipelined_hopper.configs
        recorded = {"kwargs": dict(cfg.kwargs), "num_warps": cfg.num_warps, "num_stages": cfg.num_stages}
        return Prepared(lambda: m.matmul(a, b), lambda c: {"c": c},
                        lambda _w=False: {"source": "internal", "values": recorded}, source)


TLX_INDUCTOR_REGISTRY = "triton.language.extra.tlx.inductor.registry"
# The Inductor implementations prepared in this process (Inductor.prepare).
_INDUCTOR_IMPLS_RUN = set()


class Inductor(Impl):
    """``torch.compile`` of one matmul with Inductor's ``max-autotune``, with
    TorchTLX off or allowed. Inductor autotunes among its own candidates
    (the library call, its Triton templates and, when allowed, the TLX
    templates of the active Triton) while the first call compiles, inside
    ``prepare``; the record names the kind of kernel it chose."""

    op, config_source = GEMM, "autotune"
    # Only one of the two can be measured per process (prepare), so a run
    # without --impl takes neither; name one with --impl.
    selected_by_default = False

    def __init__(self, tlx):
        self.tlx = tlx
        self.name = "inductor-tlx" if tlx else "inductor"
        self.summary = ("torch.compile(mode='max-autotune-no-cudagraphs') of torch.matmul, "
                        + ("TorchTLX allowed: the TLX templates compete in Inductor's autotuning"
                           if tlx else "TorchTLX off"))

    def available(self, cc):
        if self.tlx:
            return (_try_import("import " + TLX_INDUCTOR_REGISTRY)
                    or _try_import("from torch._inductor.heuristics.template import tlx")
                    or _need_cc(cc, majors=(9, 10)))
        return _try_import("import triton") or _need_cc(cc, minimum=(8, 0))

    def prepare(self, case):
        # Measured on an H100 (442368 x 448 x 192, B stored K x N): inductor
        # took 0.216 ms in a run that also had inductor-tlx and 0.282 ms in a
        # run of its own (0.283 ms with upstream Triton), with the same
        # generated code. The cause is not known, so one process measures only
        # one of the two: the first one prepared.
        other = "inductor" if self.tlx else "inductor-tlx"
        if other in _INDUCTOR_IMPLS_RUN:
            raise ValueError(f"{other} already ran in this process, and inductor measures differently when "
                             "inductor-tlx ran in the same process; run inductor and inductor-tlx in separate runs")
        _INDUCTOR_IMPLS_RUN.add(self.name)

        import torch
        from torch._inductor import config
        from torch._inductor.utils import run_and_get_code

        # A fresh code object per case: Dynamo keys its cache on the code
        # object, so one shared function would be recompiled for every shape
        # until its cache limit, and then silently run eagerly.
        ns = {}
        exec("def mm(x, y):\n    return torch.matmul(x, y)\n", {"torch": torch}, ns)  # noqa: S102 - fixed source
        compiled = torch.compile(ns["mm"], mode="max-autotune-no-cudagraphs", fullgraph=True, dynamic=False)
        mode = "allow" if self.tlx else None
        a, b = case.a, case.b_kn
        # No cache may carry a choice from one mode into the other.
        with config.patch({"triton.tlx_mode": mode, "fx_graph_cache": False,
                           "autotune_local_cache": False, "autotune_remote_cache": False}):
            _, codes = run_and_get_code(compiled, a, b)
        code = "\n".join(codes)
        if re.search(r"\btlx\.", code):
            chosen = "tlx-template"
        elif re.search(r"extern_kernels\.(mm|addmm|bmm)\b", code):
            chosen = "library"
        elif "@triton.jit" in code:
            chosen = "triton-template"
        else:
            raise RuntimeError("Inductor generated no kernel for the matmul")
        values = {"tlx_mode": mode or "off", "chosen": chosen,
                  "kernels": re.findall(r"def (triton_\w+)\(", code)[:4]}
        return Prepared(lambda: compiled(a, b), lambda c: {"c": c},
                        lambda _w=False: {"source": "autotune", "values": values})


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


class TLXHopperAttention(Impl):
    name, op = "tlx-hopper", ATTENTION
    summary = "TLX Hopper attention tutorial (warp-specialized, pipelined, ping-pong between two MMA groups)"

    def available(self, cc):
        return (_try_import("import triton.language.extra.tlx")
                or _third_party_missing("tlx-hopper-attention") or _need_cc(cc, majors=(9,)))

    def prepare(self, case):
        if case.storage != "bhsd":
            raise ValueError("the TLX Hopper attention tutorial takes contiguous B x H x S x D tensors; "
                             "run with --attn-layout bhsd")
        m, source = third_party.load("tlx-hopper-attention")
        block_n = max(c.kwargs["BLOCK_N"] for c in m.configs)
        if case.shape.D < block_n:
            raise ValueError(f"the TLX Hopper attention tutorial's config has BLOCK_N={block_n} and asserts "
                             f"BLOCK_N <= HEAD_DIM; this case has D={case.shape.D}")
        if case.shape.phase == "bwd" and case.shape.S_q % 128:
            raise ValueError("the TLX Hopper attention backward needs a sequence length that is a multiple of 128")
        causal, scale = case.shape.causal, case.scale

        def forward(q, k, v):
            return m.attention(q, k, v, scale, causal)

        return _attention_prepared(case, forward, lambda _w=False: {"source": "internal", "values": None}, source)


# --------------------------------------------------------- paged attention

class VllmFlashAttnVarlen(Impl):
    """FlashAttention's varlen path over a paged KV cache, exactly the way
    vLLM calls it (Issue #184): ``vllm_flash_attn``'s own
    ``flash_attn_varlen_func`` (the Python entry point onto the
    ``_vllm_fa2_C::varlen_fwd`` kernel a real vLLM serving capture's
    single largest kernel calls -- ``accelbench_attribution.
    nsys_attribution``'s own ``_ATEN_OP_KINDS`` docstring) when that
    package is importable, else the upstream ``flash_attn`` package's own
    ``flash_attn_varlen_func`` with a ``block_table`` argument (the same
    function signature; ``vllm_flash_attn`` is a maintained fork of it).
    Either package missing is not an error: ``available`` reports it, the
    same as every other optional implementation in this module, and the
    case is skipped rather than failing the run."""

    name, op, config_source = "vllm-flash-varlen", PAGED_ATTENTION, "library"
    summary = ("FlashAttention varlen over a paged KV cache, vLLM's own call shape: "
               "vllm_flash_attn's flash_attn_varlen_func when importable, else upstream "
               "flash_attn's flash_attn_varlen_func with a block_table")

    def _unavailable_reason(self):
        vllm_reason = _try_import("import vllm_flash_attn")
        if vllm_reason is None:
            return None
        flash_attn_reason = _try_import("from flash_attn import flash_attn_varlen_func")
        if flash_attn_reason is None:
            return None
        return f"neither vllm_flash_attn nor flash_attn is importable ({vllm_reason}; {flash_attn_reason})"

    def available(self, cc):
        return self._unavailable_reason() or _need_cc(cc, minimum=(8, 0))

    def _resolve_fn(self):
        try:
            import vllm_flash_attn

            return vllm_flash_attn.flash_attn_varlen_func, "library:vllm_flash_attn"
        except ImportError:
            from flash_attn import flash_attn_varlen_func

            return flash_attn_varlen_func, "library:flash_attn"

    def prepare(self, case):
        shape = case.shape
        fn, source = self._resolve_fn()
        causal, scale = shape.causal, case.scale
        # flash_attn's own window_size convention: (left, right) context
        # around each query, -1 meaning unbounded; a sliding window of W
        # tokens (this case's own kv_lens already include the query
        # token itself) means W - 1 tokens of *earlier* context plus the
        # query's own position, with no look-ahead under causal masking.
        window = (shape.sliding_window - 1, 0) if shape.sliding_window is not None else (-1, -1)
        k_cache, v_cache = case.kv_cache[:, :, 0], case.kv_cache[:, :, 1]

        def call():
            return fn(
                case.q, k_cache, v_cache, cu_seqlens_q=case.cu_seqlens_q, cu_seqlens_k=case.cu_seqlens_k,
                max_seqlen_q=max(shape.q_lens), max_seqlen_k=max(shape.kv_lens), causal=causal,
                softmax_scale=scale, window_size=window, block_table=case.block_table_padded)

        def outputs(o):
            o = o[0] if isinstance(o, tuple) else o
            return {"o": o}

        return Prepared(call, outputs, lambda _w=False: {"source": "library", "values": {"backend": source}},
                        source)


class FlashInferPaged(Impl):
    """FlashInfer's ``BatchPrefillWithPagedKVCacheWrapper``, planned once
    per case over the same paged KV cache (Issue #184). One wrapper
    handles every sequence of a mixed prefill/decode batch (a decode
    sequence is simply one whose own ``q_len`` is 1); FlashInfer has no
    separate "decode" entry point needed for that case, so this is the
    one implementation, not two."""

    name, op, config_source = "flashinfer-paged", PAGED_ATTENTION, "library"
    summary = ("FlashInfer BatchPrefillWithPagedKVCacheWrapper over the same paged KV cache "
               "(one planned batch covers both prefill- and decode-length sequences)")

    # 128 MiB, FlashInfer's own documented default workspace size.
    _WORKSPACE_BYTES = 128 * 1024 * 1024

    def available(self, cc):
        return _try_import("import flashinfer") or _need_cc(cc, minimum=(8, 0))

    def prepare(self, case):
        import torch
        import flashinfer

        shape = case.shape
        workspace = torch.empty(self._WORKSPACE_BYTES, dtype=torch.uint8, device="cuda")
        wrapper = flashinfer.BatchPrefillWithPagedKVCacheWrapper(workspace, kv_layout="NHD")
        # This case's own KV cache is laid out [num_blocks, block_size, 2,
        # kv_heads, D] (cli.py's --kv-layout vllm, PagedAttentionCase's
        # own docstring): FlashInfer's combined-tensor convention puts
        # the K/V axis before block_size instead, [num_blocks, 2,
        # block_size, kv_heads, D] -- transposed (and made contiguous,
        # since a transposed view's strides are not what FlashInfer's own
        # kernel expects) once per case, not per call.
        kv_cache_fi = case.kv_cache.transpose(1, 2).contiguous()
        window_left = shape.sliding_window - 1 if shape.sliding_window is not None else -1
        wrapper.plan(
            qo_indptr=case.cu_seqlens_q, paged_kv_indptr=case.paged_kv_indptr,
            paged_kv_indices=case.paged_kv_indices, paged_kv_last_page_len=case.paged_kv_last_page_len,
            num_qo_heads=shape.q_heads, num_kv_heads=shape.kv_heads, head_dim_qk=shape.D,
            page_size=shape.block_size, causal=shape.causal, window_left=window_left,
            q_data_type=case.q.dtype)

        def call():
            return wrapper.run(case.q, kv_cache_fi)

        def outputs(o):
            o = o[0] if isinstance(o, tuple) else o
            return {"o": o}

        return Prepared(call, outputs, lambda _w=False: {"source": "library", "values": None})


REGISTRY = [
    CuBLAS(), TritonPlain(), Triton09(False), Triton09(True), TLXGemm(True), TLXGemm(False), TLXHopperGemm(),
    Inductor(False), Inductor(True),
    SDPA("cudnn"), SDPA("flash"), FA4(), TLXAttention(), TLXHopperAttention(),
    VllmFlashAttnVarlen(), FlashInferPaged(),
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


class PagedAttentionCase:
    """A batch of ``shape.num_sequences`` sequences sharing one paged KV
    cache (Issue #184), the input every ``paged_attention`` implementation
    and the accuracy reference run against. Only ``kv_layout="vllm"`` is
    implemented today (cli.py's ``--kv-layout``, checked here): the paged
    KV cache is one buffer, ``[num_blocks, block_size, 2, kv_heads, D]``
    (K and V interleaved on dim 2, slot 0/1) -- the layout vLLM's own
    FlashAttention backend uses, and the one a real capture's
    ``_vllm_fa2_C::varlen_fwd`` call shape names (``[num_blocks,
    block_size, 2, head_dim]`` in the Issue's own example; this case adds
    the ``kv_heads`` axis the general convention needs -- see
    ``kernel_bench/suites.py``'s ``_DIMS_BY_OP`` comment).

    Which physical block holds which sequence's tokens is assigned once,
    deterministically, by ``kernel_bench.paged_kv.assign_blocks`` (never
    affects FLOPs or accuracy, only where values are read from); every
    cache slot is filled once from the case's own input distribution,
    and then each sequence's own *new* tokens (its last ``q_len`` KV
    slots) are overwritten with freshly generated ``new_k``/``new_v`` --
    the same two tensors a real paged-attention call also receives to
    write into the cache this step, so the cache this case hands an
    implementation already holds, for the newly written range, exactly
    the K/V a real call would have just written there, not leftover
    distribution noise.

    ``q`` is packed ``[total_q, q_heads, D]`` (every sequence's own new
    tokens concatenated along dim 0, vLLM's own varlen convention --
    ``total_q = sum(q_lens)``, no batch dimension of its own).
    ``block_table_padded`` (``[num_sequences, max_blocks_per_seq]``, 0-
    padded) is FlashAttention varlen's own convention;
    ``paged_kv_indices``/``paged_kv_indptr``/``paged_kv_last_page_len``
    (every sequence's blocks concatenated unpadded, CSR-style) is
    FlashInfer's."""

    def __init__(self, shape, dtype, kv_layout, dist, seed):
        import torch

        from .inputs import fill

        if kv_layout != "vllm":
            raise ValueError("paged_attention layout must be vllm (the only one implemented today)")
        if len(shape.q_lens) != shape.num_sequences or len(shape.kv_lens) != shape.num_sequences:
            raise ValueError("shape.q_lens/kv_lens must each have shape.num_sequences entries")
        self.shape, self.dtype, self.kv_layout = shape, dtype, kv_layout
        self.scale = shape.D ** -0.5
        g = torch.Generator(device="cuda")
        g.manual_seed(seed)

        block_table = assign_blocks(shape.kv_lens, shape.block_size)
        num_blocks = total_blocks(block_table)
        total_q = sum(shape.q_lens)

        self.q = fill((total_q, shape.q_heads, shape.D), dtype, dist, g)
        cache_shape = (num_blocks, shape.block_size, 2, shape.kv_heads, shape.D)
        self.kv_cache = fill(cache_shape, dtype, dist, g)

        new_k_chunks, new_v_chunks = [], []
        for i, (q_len, kv_len) in enumerate(zip(shape.q_lens, shape.kv_lens)):
            nk = fill((q_len, shape.kv_heads, shape.D), dtype, dist, g)
            nv = fill((q_len, shape.kv_heads, shape.D), dtype, dist, g)
            new_k_chunks.append(nk)
            new_v_chunks.append(nv)
            new_positions = positions_for_sequence(block_table[i], kv_len, shape.block_size)[kv_len - q_len:]
            for slot, (block_id, offset) in enumerate(new_positions):
                self.kv_cache[block_id, offset, 0] = nk[slot]
                self.kv_cache[block_id, offset, 1] = nv[slot]
        self.new_k = torch.cat(new_k_chunks, dim=0)
        self.new_v = torch.cat(new_v_chunks, dim=0)
        self.block_table = block_table

        q_bounds = [0, *itertools.accumulate(shape.q_lens)]
        kv_bounds = [0, *itertools.accumulate(shape.kv_lens)]
        self.cu_seqlens_q = torch.tensor(q_bounds, dtype=torch.int32, device="cuda")
        self.cu_seqlens_k = torch.tensor(kv_bounds, dtype=torch.int32, device="cuda")
        max_blocks = max(len(row) for row in block_table)
        self.block_table_padded = torch.tensor(
            [row + [0] * (max_blocks - len(row)) for row in block_table], dtype=torch.int32, device="cuda")
        self.paged_kv_indices = torch.tensor(
            [b for row in block_table for b in row], dtype=torch.int32, device="cuda")
        block_count_bounds = [0, *itertools.accumulate(len(row) for row in block_table)]
        self.paged_kv_indptr = torch.tensor(block_count_bounds, dtype=torch.int32, device="cuda")
        self.paged_kv_last_page_len = torch.tensor(
            [((kv_len - 1) % shape.block_size) + 1 for kv_len in shape.kv_lens],
            dtype=torch.int32, device="cuda")

    def gathered_kv(self):
        """Per sequence, the dense ``(kv_len, kv_heads, D)`` K and V this
        case's own cache and block table encode -- gathered by indexing
        ``kv_cache`` through ``kernel_bench.paged_kv.
        positions_for_sequence`` (never by reading back ``new_k``/
        ``new_v`` directly, which would only prove those two tensors
        equal themselves): what ``accuracy.paged_attention`` runs its
        dense fp64 SDPA reference against, one sequence's own K/V at a
        time. Returns ``(list_of_K, list_of_V)``, each of length
        ``shape.num_sequences``."""
        shape = self.shape
        device = self.kv_cache.device
        ks, vs = [], []
        for i, kv_len in enumerate(shape.kv_lens):
            positions = positions_for_sequence(self.block_table[i], kv_len, shape.block_size)
            idx_b = [b for b, _o in positions]
            idx_o = [o for _b, o in positions]
            ks.append(self.kv_cache[idx_b, idx_o, 0].to(device))
            vs.append(self.kv_cache[idx_b, idx_o, 1].to(device))
        return ks, vs

    def layout(self):
        return {
            "kv_layout": self.kv_layout,
            "q": {"stored": "packed [total_q, q_heads, D]", "shape": list(self.q.shape)},
            "kv_cache": {"stored": "[num_blocks, block_size, 2, kv_heads, D]", "shape": list(self.kv_cache.shape)},
            "block_table": {"shape": [len(self.block_table), max(len(r) for r in self.block_table)]},
        }
