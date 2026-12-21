# Probe Transformer Engine fused RoPE (thd + cu_seqlens, as Megatron uses with apply_rope_fusion)
# against the unfused path on this GPU.
import torch
from transformer_engine.pytorch.attention.rope import apply_rotary_pos_emb, RotaryPositionEmbedding
torch.manual_seed(0)
H, D = 16, 128
lens = [1179, 900, 1300, 64]
cu = torch.tensor([0] + list(torch.cumsum(torch.tensor(lens), 0)), dtype=torch.int32, device="cuda")
T = int(cu[-1])
t = torch.randn(T, H, D, device="cuda", dtype=torch.bfloat16)
freqs = RotaryPositionEmbedding(D, rotary_base=1000000)(max(lens)).cuda()
fused = apply_rotary_pos_emb(t, freqs, tensor_format="thd", fused=True, cu_seqlens=cu)
unf = apply_rotary_pos_emb(t, freqs, tensor_format="thd", fused=False, cu_seqlens=cu)
print("rope fused nan", torch.isnan(fused).any().item(), "unfused nan", torch.isnan(unf).any().item(),
      "max_abs_diff", (fused.float() - unf.float()).abs().max().item())
import transformer_engine.pytorch as te
x = torch.randn(T, 1024, device="cuda", dtype=torch.bfloat16)
n = te.RMSNorm(1024, eps=1e-6, params_dtype=torch.bfloat16).cuda()
y = n(x); ref = (x.float() * torch.rsqrt(x.float().pow(2).mean(-1, keepdim=True) + 1e-6)).to(torch.bfloat16)
print("rmsnorm nan", torch.isnan(y).any().item(), "max_abs_diff", (y.float() - ref.float()).abs().max().item())
l = te.LayerNormLinear(1024, 4096, normalization="RMSNorm", params_dtype=torch.bfloat16, bias=False).cuda()
print("layernormlinear nan", torch.isnan(l(x)).any().item())
