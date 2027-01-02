"""Accuracy against a float64 reference computed on the GPU.

For each output, every implementation's result is compared with the float64
result of the same inputs: the largest and the mean absolute difference, and
the number of elements that are NaN or infinite. Next to them, the record
carries the same two numbers for the float64 result rounded to the case's
dtype (``ref_rounding``): the error that only rounding the exact answer to
the dtype already makes, which no implementation can go below on average.

The reference is computed in chunks (rows of the GEMM output; groups of heads
of the attention) so that its float64 intermediates stay within a memory
budget, and all implementations of a case are compared in one pass.
"""

REFERENCE_BUDGET_BYTES = 1 << 30


class _Acc:
    """Running absolute-difference statistics of one output. Elements that
    are NaN or infinite are counted in ``nonfinite`` and left out of
    ``max_abs`` and ``mean_abs``, whose denominator is the number of finite
    elements; with no finite element both are None, never 0."""

    def __init__(self):
        self.max_abs = None
        self.sum_abs = 0.0
        self.finite = 0
        self.nonfinite = 0

    def add_counts(self, elements, nonfinite, max_abs, sum_abs):
        """Add a chunk: its element count, how many are not finite, and the
        largest and the sum of the absolute differences of the finite ones
        (``max_abs`` None when none is finite)."""
        self.nonfinite += nonfinite
        finite = elements - nonfinite
        if finite > 0:
            self.finite += finite
            self.sum_abs += sum_abs
            self.max_abs = max_abs if self.max_abs is None else max(self.max_abs, max_abs)

    def add(self, diff):
        import torch

        finite = torch.isfinite(diff)
        n_bad = int((~finite).sum().item())
        d = diff[finite].abs() if n_bad else diff.abs()
        if d.numel():
            self.add_counts(diff.numel(), n_bad, float(d.max().item()), float(d.sum().item()))
        else:
            self.add_counts(diff.numel(), n_bad, None, 0.0)

    def result(self):
        return {
            "max_abs": self.max_abs,
            "mean_abs": self.sum_abs / self.finite if self.finite else None,
            "nonfinite": self.nonfinite,
            "elements": self.finite + self.nonfinite,
        }


class _Collector:
    """Accuracy of every implementation of a case, filled chunk by chunk.
    One implementation whose output cannot be compared (wrong shape, or an
    error while comparing) gets an ``error`` of its own; the others are not
    affected."""

    def __init__(self, reference, impls):
        self.reference, self.impls = reference, list(impls)
        self.accs, self.rounding, self.ref_abs, self.failed = {}, {}, {}, {}

    def compare(self, ref, dtype, out_slices, name):
        self.ref_abs[name] = max(self.ref_abs.get(name, 0.0), float(ref.abs().max().item()))
        self.rounding.setdefault(name, _Acc()).add(ref.to(dtype).double() - ref)
        for impl, out in out_slices.items():
            if impl in self.failed:
                continue
            try:
                if isinstance(out, Exception):
                    raise out
                if tuple(out.shape) != tuple(ref.shape):
                    raise ValueError(f"output {name} has shape {list(out.shape)}, the reference {list(ref.shape)}")
                self.accs.setdefault(impl, {}).setdefault(name, _Acc()).add(out.double() - ref)
            except Exception as e:  # noqa: BLE001
                self.failed[impl] = f"{type(e).__name__}: {e}"[:500]

    def finish(self):
        result = {}
        for impl in self.impls:
            if impl in self.failed:
                result[impl] = {"reference": self.reference, "outputs": {}, "error": self.failed[impl]}
                continue
            outputs = {}
            for name, acc in self.accs.get(impl, {}).items():
                entry = acc.result()
                entry["ref_abs_max"] = self.ref_abs[name]
                r = self.rounding[name].result()
                entry["ref_rounding"] = {"max_abs": r["max_abs"], "mean_abs": r["mean_abs"]}
                outputs[name] = entry
            result[impl] = {"reference": self.reference, "outputs": outputs}
        return result


def _slices(outputs, name, index):
    """Each implementation's chunk of output ``name``, or the exception that
    taking it raised (a missing output), which then becomes that
    implementation's comparison error."""
    out = {}
    for impl, o in outputs.items():
        try:
            out[impl] = o[name][index]
        except Exception as e:  # noqa: BLE001
            out[impl] = e
    return out


def gemm(case, outputs):
    """``outputs``: impl -> {"c": M x N tensor}. Returns impl -> accuracy."""
    import torch

    M, N, K = case.shape.M, case.shape.N, case.shape.K
    b64 = case.b_kn.double()
    # Per row of a chunk: one float64 row of A, and three float64 rows of
    # N values (the reference, its rounding and one difference).
    rows = max(1, min(M, REFERENCE_BUDGET_BYTES // ((K + 3 * N) * 8)))
    col = _Collector("float64 matmul on the GPU", outputs)
    with torch.no_grad():
        for r0 in range(0, M, rows):
            r1 = min(M, r0 + rows)
            ref = case.a[r0:r1].double() @ b64
            col.compare(ref, case.dtype, _slices(outputs, "c", slice(r0, r1)), "c")
            del ref
    del b64
    return col.finish()


def attention(case, outputs):
    """``outputs``: impl -> {"o": ...} (forward) or {"dq", "dk", "dv"}
    (backward), each a B x H x S x D view. Returns impl -> accuracy."""
    import torch

    s = case.shape
    per_head = s.S_q * s.S_kv * 8 * (1 if s.phase == "fwd" else 4)
    heads = max(1, min(s.H, REFERENCE_BUDGET_BYTES // max(1, per_head)))
    col = _Collector("float64 scaled_dot_product_attention (math backend) on the GPU", outputs)
    sdpa = torch.nn.functional.scaled_dot_product_attention
    for b in range(s.B):
        for h0 in range(0, s.H, heads):
            h1 = min(s.H, h0 + heads)
            q, k, v = (t[b, h0:h1].detach().double() for t in (case.qh, case.kh, case.vh))
            if s.phase == "fwd":
                with torch.no_grad():
                    refs = {"o": sdpa(q, k, v, is_causal=s.causal, scale=case.scale)}
            else:
                for t in (q, k, v):
                    t.requires_grad_(True)
                with torch.enable_grad():
                    o = sdpa(q, k, v, is_causal=s.causal, scale=case.scale)
                    dq, dk, dv = torch.autograd.grad(o, (q, k, v), case.grad_output[b, h0:h1].double())
                refs = {"dq": dq, "dk": dk, "dv": dv}
                del o
            with torch.no_grad():
                for name, ref in refs.items():
                    col.compare(ref, case.dtype, _slices(outputs, name, (b, slice(h0, h1))), name)
            del refs, q, k, v
    return col.finish()


def paged_attention(case, outputs):
    """``outputs``: impl -> {"o": packed [total_q, q_heads, D] tensor, the
    same layout ``case.q`` itself has}. Returns impl -> accuracy.

    The reference is a plain, dense float64 ``scaled_dot_product_attention``
    per sequence, run against that sequence's own K/V gathered out of the
    paged cache by ``case.gathered_kv()`` (``kernel_bench.paged_kv.
    positions_for_sequence``'s own index math, proven separately against
    hand-built tiny examples in ``tests/unit/test_paged_kv.py`` -- this
    function only ever calls the already-gathered tensors, never repeats
    that address math itself). GQA (``kv_heads < q_heads``) is expanded by
    ``repeat_interleave`` before the call, since ``scaled_dot_product_
    attention`` has no *numerically* equivalent GQA argument across every
    torch build this package supports: a group of
    ``q_heads // kv_heads`` query heads shares one K/V head's own values.
    ``is_causal`` is never used directly: it assumes a square, top-left-
    aligned mask (``q_len == kv_len``), which does not hold for a decode
    step (``q_len`` as small as 1 against a long ``kv_len``) -- an
    explicit boolean mask is built instead, covering causal masking and
    an optional sliding window together."""
    import torch

    s = case.shape
    sdpa = torch.nn.functional.scaled_dot_product_attention
    group = s.q_heads // s.kv_heads
    ks, vs = case.gathered_kv()
    col = _Collector("float64 scaled_dot_product_attention (math backend) over the gathered, dense KV", outputs)
    q_bounds = [0]
    for n in s.q_lens:
        q_bounds.append(q_bounds[-1] + n)
    with torch.no_grad():
        for i, (q_len, kv_len) in enumerate(zip(s.q_lens, s.kv_lens)):
            q_chunk = case.q[q_bounds[i]:q_bounds[i + 1]].detach().double()  # [q_len, q_heads, D]
            q = q_chunk.transpose(0, 1).unsqueeze(0)  # [1, q_heads, q_len, D]
            k = ks[i].detach().double().transpose(0, 1).repeat_interleave(group, dim=0).unsqueeze(0)
            v = vs[i].detach().double().transpose(0, 1).repeat_interleave(group, dim=0).unsqueeze(0)
            mask = _attend_mask(q_len, kv_len, s.causal, s.sliding_window, q.device)
            ref = sdpa(q, k, v, attn_mask=mask, scale=case.scale)  # [1, q_heads, q_len, D]
            ref = ref[0].transpose(0, 1)  # [q_len, q_heads, D], the packed convention outputs share
            col.compare(ref, case.dtype, _slices(outputs, "o", slice(q_bounds[i], q_bounds[i + 1])), "o")
            del q, k, v, ref, q_chunk
    return col.finish()


def _attend_mask(q_len, kv_len, causal, sliding_window, device):
    """A ``[q_len, kv_len]`` boolean mask (``True`` = attend), built once
    per sequence instead of relying on ``scaled_dot_product_attention``'s
    own ``is_causal``, which assumes ``q_len == kv_len`` (a square, top-
    left-aligned mask) -- not true of a decode step, where ``q_len`` can
    be as small as 1 against a long ``kv_len`` that already holds every
    earlier token. Query token ``i`` of this chunk may attend to KV
    position ``0..prior_len + i`` inclusive (``prior_len = kv_len -
    q_len``, the context that preceded this call's own new tokens), and
    no further back than ``sliding_window`` positions when one is set."""
    import torch

    if not causal and sliding_window is None:
        return torch.ones(q_len, kv_len, dtype=torch.bool, device=device)
    prior_len = kv_len - q_len
    q_idx = torch.arange(q_len, device=device).unsqueeze(1)
    k_idx = torch.arange(kv_len, device=device).unsqueeze(0)
    if causal:
        allowed = k_idx <= (prior_len + q_idx)
    else:
        allowed = torch.ones(q_len, kv_len, dtype=torch.bool, device=device)
    if sliding_window is not None:
        allowed = allowed & (k_idx > (prior_len + q_idx - sliding_window))
    return allowed
