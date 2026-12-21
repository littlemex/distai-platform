import os, threading, time, torch
def inner_loss(y):
    return (y @ y.T).float().pow(2).mean()
def train_step(model, opt, x):
    opt.zero_grad(set_to_none=True)
    loss = inner_loss(model(x))
    loss.backward()
    opt.step()
    return loss
def side_worker():
    while True:
        time.sleep(0.5)
threading.Thread(target=side_worker, name="side-worker", daemon=True).start()
model = torch.nn.Sequential(torch.nn.Linear(4096, 4096), torch.nn.GELU(), torch.nn.Linear(4096, 4096)).cuda()
opt = torch.optim.AdamW(model.parameters(), lr=1e-4)
x = torch.randn(1024, 4096, device="cuda")
print("pid", os.getpid(), flush=True)
step = 0
while True:
    loss = train_step(model, opt, x)
    step += 1
    if step % 200 == 0:
        print("step", step, float(loss), flush=True)
