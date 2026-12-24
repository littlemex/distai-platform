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
    def __init__(self):
        self.max_abs = 0.0
        self.sum_abs = 0.0
        self.count = 0
        self.nonfinite = 0

    def add(self, diff):
        import torch

        finite = torch.isfinite(diff)
        n_bad = int((~finite).sum().item())
        self.nonfinite += n_bad
        d = diff[finite].abs() if n_bad else diff.abs()
        if d.numel():
            self.max_abs = max(self.max_abs, float(d.max().item()))
            self.sum_abs += float(d.sum().item())
        self.count += diff.numel()

    def result(self):
        return {
            "max_abs": self.max_abs,
            "mean_abs": self.sum_abs / self.count if self.count else None,
            "nonfinite": self.nonfinite,
            "elements": self.count,
        }


def _compare(ref, dtype, out_slices, rounding, ref_abs, accs, name):
    ref_abs[name] = max(ref_abs.get(name, 0.0), float(ref.abs().max().item()))
    rounding.setdefault(name, _Acc()).add(ref.to(dtype).double() - ref)
    for impl, out in out_slices.items():
        accs.setdefault(impl, {}).setdefault(name, _Acc()).add(out.double() - ref)


def _finish(reference, accs, rounding, ref_abs, impls):
    result = {}
    for impl in impls:
        outputs = {}
        for name, acc in accs.get(impl, {}).items():
            entry = acc.result()
            entry["ref_abs_max"] = ref_abs[name]
            r = rounding[name].result()
            entry["ref_rounding"] = {"max_abs": r["max_abs"], "mean_abs": r["mean_abs"]}
            outputs[name] = entry
        result[impl] = {"reference": reference, "outputs": outputs}
    return result


def gemm(case, outputs):
    """``outputs``: impl -> {"c": M x N tensor}. Returns impl -> accuracy."""
    import torch

    M, N, K = case.shape.M, case.shape.N, case.shape.K
    b64 = case.b_kn.double()
    # Per row of a chunk: one float64 row of A, and three float64 rows of
    # N values (the reference, its rounding and one difference).
    rows = max(1, min(M, REFERENCE_BUDGET_BYTES // ((K + 3 * N) * 8)))
    accs, rounding, ref_abs = {}, {}, {}
    with torch.no_grad():
        for r0 in range(0, M, rows):
            r1 = min(M, r0 + rows)
            ref = case.a[r0:r1].double() @ b64
            _compare(ref, case.dtype, {i: o["c"][r0:r1] for i, o in outputs.items()}, rounding, ref_abs, accs, "c")
            del ref
    del b64
    return _finish("float64 matmul on the GPU", accs, rounding, ref_abs, list(outputs))


def attention(case, outputs):
    """``outputs``: impl -> {"o": ...} (forward) or {"dq", "dk", "dv"}
    (backward), each a B x H x S x D view. Returns impl -> accuracy."""
    import torch

    s = case.shape
    per_head = s.S_q * s.S_kv * 8 * (1 if s.phase == "fwd" else 4)
    heads = max(1, min(s.H, REFERENCE_BUDGET_BYTES // max(1, per_head)))
    accs, rounding, ref_abs = {}, {}, {}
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
                    _compare(ref, case.dtype, {i: o[name][b, h0:h1].detach() for i, o in outputs.items()},
                             rounding, ref_abs, accs, name)
            del refs, q, k, v
    return _finish("float64 scaled_dot_product_attention (math backend) on the GPU", accs, rounding, ref_abs,
                   list(outputs))
