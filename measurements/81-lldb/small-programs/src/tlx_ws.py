import sys, torch, importlib.util
p = "/root/tlxvenv/lib/python3.12/site-packages/tlx/tutorials/vector-add2.py"
spec = importlib.util.spec_from_file_location("va2", p); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
n = 98432
x, y, a, b = (torch.rand(n, device="cuda") for _ in range(4))
for _ in range(2):
    o1, o2 = m.add2_warp_specialized(x, y, a, b)
torch.cuda.synchronize()
print("ws ok", (o1 - (x + y)).abs().max().item(), (o2 - (a + b)).abs().max().item(), flush=True)
