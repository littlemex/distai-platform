#!/usr/bin/env python3
"""Weight-sync-shaped NCCL broadcast benchmark across two Pods, outside Ray/miles.

miles' UpdateWeightFromDistributed broadcasts the HF-converted weights from trainer rank 0 to every
rollout engine (one group: 1 + n_engines ranks), bucket by bucket, and its `update_weights_time`
only covers host-side enqueue + the engines' RPC returning. This measures the transfer itself with
a device sync on every rank.

  # on the source pod (rank 0, 1 process):
  python3 bcast_bench.py --rank-base 0 --nlocal 1 --world 7 --master <src-pod-ip>
  # on the receiver pod (ranks 1..6):
  python3 bcast_bench.py --rank-base 1 --nlocal 6 --world 7 --master <src-pod-ip>
Env decides the transport (NCCL_NET=Socket or the default Libfabric/EFA plugin).
"""
import argparse, os, time
import torch, torch.distributed as dist, torch.multiprocessing as mp


def worker(local, a):
    rank = a.rank_base + local
    torch.cuda.set_device(local)
    os.environ.update(MASTER_ADDR=a.master, MASTER_PORT=str(a.port))
    dist.init_process_group("nccl", rank=rank, world_size=a.world, device_id=torch.device("cuda", local))
    total = int(a.total_gb * 2**30)
    bucket = int(a.bucket_mb * 2**20)
    bufs = [torch.empty(min(bucket, total - o) // 2, dtype=torch.bfloat16, device="cuda") for o in range(0, total, bucket)]
    res = []
    for it in range(a.iters + 1):
        dist.barrier(); torch.cuda.synchronize()
        t = time.perf_counter()
        hs = [dist.broadcast(b, 0, async_op=True) for b in bufs]
        for h in hs:
            h.wait()
        t_enq = time.perf_counter() - t
        torch.cuda.synchronize()
        t_all = time.perf_counter() - t
        dist.barrier()
        if it:
            res.append((t_enq, t_all))
    if rank in (0, 1):
        med = sorted(r[1] for r in res)[len(res) // 2]
        print(f"rank {rank} net={os.environ.get('NCCL_NET', 'default')} total={a.total_gb}GiB buckets={len(bufs)} "
              f"host_enqueue_s={[round(r[0], 4) for r in res]} synced_s={[round(r[1], 3) for r in res]} "
              f"median_synced_s={med:.3f} GB/s={total / med / 1e9:.2f}", flush=True)
    dist.destroy_process_group()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank-base", type=int, required=True)
    ap.add_argument("--nlocal", type=int, required=True)
    ap.add_argument("--world", type=int, required=True)
    ap.add_argument("--master", required=True)
    ap.add_argument("--port", type=int, default=29611)
    ap.add_argument("--total-gb", type=float, default=3.2)   # Qwen3-1.7B bf16 (tied embeddings) ~3.2 GiB
    ap.add_argument("--bucket-mb", type=float, default=512)
    ap.add_argument("--iters", type=int, default=5)
    mp.spawn(worker, args=(ap.parse_args(),), nprocs=ap.parse_args().nlocal)
