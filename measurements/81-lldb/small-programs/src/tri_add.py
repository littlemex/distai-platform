import os, sys, torch, triton, triton.language as tl

@triton.jit
def add_kernel(x_ptr, y_ptr, out_ptr, n, BLOCK: tl.constexpr):
    pid = tl.program_id(axis=0)
    offs = pid * BLOCK + tl.arange(0, BLOCK)
    mask = offs < n
    x = tl.load(x_ptr + offs, mask=mask)
    y = tl.load(y_ptr + offs, mask=mask)
    out = x * 2.0 + y          # TRITON_LINE
    tl.store(out_ptr + offs, out, mask=mask)

n = 1 << 16
x = torch.arange(n, device="cuda", dtype=torch.float32)
y = torch.ones(n, device="cuda", dtype=torch.float32)
o = torch.empty_like(x)
iters = int(sys.argv[1]) if len(sys.argv) > 1 else 3
for _ in range(iters):
    add_kernel[(triton.cdiv(n, 1024),)](x, y, o, n, BLOCK=1024)
torch.cuda.synchronize()
print("triton", triton.__version__, "o[5]=", o[5].item(), "file", __file__, flush=True)
