#!/usr/bin/env python3
"""Per-rollout timings from a miles job log, read from the perf dicts miles itself logs.

trainer rank 0 'perf N: {...}'   -> step_time, update_weights_time, train_time, train_wait_time
rollout manager 'perf N: {...}'  -> rollout_time
Prints one row per rollout id and the mean/median over rollouts >= --skip (default 1, i.e.
the first iteration with NCCL group setup and warm-up excluded).
"""
import ast, re, statistics, sys

path = sys.argv[1]; skip = int(sys.argv[2]) if len(sys.argv) > 2 else 1
tr, ro = {}, {}
pat = re.compile(r"\[(?:[^\]]*) (actor_cell0_rank0|rollout_manager)\] \S+ - perf (\d+): (\{.*\})")
for line in open(path, errors="replace"):
    m = pat.search(line)
    if not m:
        continue
    try:
        d = ast.literal_eval(m.group(3))
    except Exception:
        continue
    (tr if m.group(1).startswith("actor") else ro)[int(m.group(2))] = d
keys = [("rollout_time", ro), ("train_wait_time", tr), ("train_time", tr), ("update_weights_time", tr), ("step_time", tr)]
print("rollout " + " ".join(f"{k:>20}" for k, _ in keys))
ids = sorted(set(tr) | set(ro))
for i in ids:
    print(f"{i:>7} " + " ".join(f"{src.get(i, {}).get('perf/' + k, float('nan')):>20.3f}" for k, src in keys))
sel = [i for i in ids if i >= skip and i in tr]
if sel:
    for agg, fn in (("mean", statistics.mean), ("median", statistics.median)):
        vals = []
        for k, src in keys:
            xs = [src[i]["perf/" + k] for i in sel if i in src and "perf/" + k in src[i]]
            vals.append(fn(xs) if xs else float("nan"))
        print(f"{agg + f'(>={skip})':>7} " + " ".join(f"{v:>20.3f}" for v in vals))
