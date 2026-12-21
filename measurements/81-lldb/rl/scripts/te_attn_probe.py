# Probe Transformer Engine DotProductAttention on this GPU with the packed (thd) layout Megatron
# uses under --use-dynamic-batch-size, once per backend, and report NaN / max error vs SDPA.
import os, sys, torch
backend = sys.argv[1]
os.environ.update({"flash": {"NVTE_FLASH_ATTN": "1", "NVTE_FUSED_ATTN": "0", "NVTE_UNFUSED_ATTN": "0"},
                   "fused": {"NVTE_FLASH_ATTN": "0", "NVTE_FUSED_ATTN": "1", "NVTE_UNFUSED_ATTN": "0"},
                   "unfused": {"NVTE_FLASH_ATTN": "0", "NVTE_FUSED_ATTN": "0", "NVTE_UNFUSED_ATTN": "1"},
                   "auto": {}}[backend])
os.environ.setdefault("NVTE_DEBUG", "1"); os.environ.setdefault("NVTE_DEBUG_LEVEL", "2")
import transformer_engine.pytorch as te
torch.manual_seed(0)
H, G, D = 16, 8, 128
lens = [int(x) for x in (sys.argv[2].split(',') if len(sys.argv) > 2 else '1179,900,1300,64'.split(','))]
cu = torch.tensor([0] + list(torch.cumsum(torch.tensor(lens), 0)), dtype=torch.int32, device="cuda")
T = int(cu[-1])
q = torch.randn(T, H, D, device="cuda", dtype=torch.bfloat16, requires_grad=True)
k = torch.randn(T, G, D, device="cuda", dtype=torch.bfloat16, requires_grad=True)
v = torch.randn(T, G, D, device="cuda", dtype=torch.bfloat16, requires_grad=True)
attn = te.DotProductAttention(H, D, num_gqa_groups=G, qkv_format="thd", attn_mask_type="padding_causal").cuda()
try:
    o = attn(q, k, v, cu_seqlens_q=cu, cu_seqlens_kv=cu, max_seqlen_q=max(lens), max_seqlen_kv=max(lens))
    o.float().sum().backward()
except Exception as e:
    print(backend, "ERROR", repr(e)[:400]); sys.exit(0)
o = o.view(T, H, D)
# reference: per-sequence SDPA
ref = []
for i in range(len(lens)):
    s, e = int(cu[i]), int(cu[i + 1])
    qi = q[s:e].transpose(0, 1).unsqueeze(0); ki = k[s:e].repeat_interleave(H // G, 1).transpose(0, 1).unsqueeze(0)
    vi = v[s:e].repeat_interleave(H // G, 1).transpose(0, 1).unsqueeze(0)
    ref.append(torch.nn.functional.scaled_dot_product_attention(qi, ki, vi, is_causal=True)[0].transpose(0, 1))
ref = torch.cat(ref)
print(backend, "out_nan", torch.isnan(o).any().item(), "grad_nan", torch.isnan(q.grad).any().item(),
      "max_abs_err_vs_sdpa", (o.float() - ref.float()).abs().max().item())
