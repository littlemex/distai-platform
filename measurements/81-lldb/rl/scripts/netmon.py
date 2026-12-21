#!/usr/bin/env python3
"""netmon.py [--interval 0.05] [--until-rate MBps --dir rx|tx] -- sample eth0 and EFA (rdma) byte
counters of this Pod (the EFA counters are only read if sysfs exposes hw_counters; in these
Pods it does not, so only eth0 is seen).

Default: print one line per burst (contiguous intervals above 50 MB/s) with start time, duration,
bytes and peak rate, per device class (eth0 = TCP/socket, efa = sum of rdma*/hw_counters).
With --until-rate: exit as soon as the rate on any device class exceeds the threshold (a trigger
for "the weight sync has started").
"""
import argparse, glob, time, datetime

def read():
    out = {}
    for l in open("/proc/net/dev"):
        if l.strip().startswith("eth0:"):
            f = l.split(":")[1].split(); out["eth0"] = (int(f[0]), int(f[8]))
    rx = tx = 0
    for d in glob.glob("/sys/class/infiniband/*/ports/1/hw_counters"):
        try:
            rx += int(open(d + "/rx_bytes").read())
            tx += int(open(d + "/tx_bytes").read())
        except OSError:
            pass
    out["efa"] = (rx, tx)
    return out

ap = argparse.ArgumentParser()
ap.add_argument("--interval", type=float, default=0.05)
ap.add_argument("--until-rate", type=float)
ap.add_argument("--dir", default="rx")
ap.add_argument("--seconds", type=float, default=1e9)
a = ap.parse_args()
prev, tp = read(), time.time()
burst = {}
end = time.time() + a.seconds
while time.time() < end:
    time.sleep(a.interval)
    cur, tc = read(), time.time()
    dt = tc - tp
    for k in cur:
        drx, dtx = cur[k][0] - prev[k][0], cur[k][1] - prev[k][1]
        r = max(drx, dtx) / dt / 1e6
        if a.until_rate is not None:
            v = (drx if a.dir == "rx" else dtx) / dt / 1e6
            if v > a.until_rate:
                print(f"trigger {k} {a.dir} {v:.0f} MB/s at {datetime.datetime.utcnow().strftime('%H:%M:%S.%f')}", flush=True)
                raise SystemExit(0)
        b = burst.get(k)
        if r > 50:
            if not b:
                burst[k] = b = {"t0": tp, "rx": 0, "tx": 0, "peak": 0}
            b["rx"] += drx; b["tx"] += dtx; b["peak"] = max(b["peak"], r); b["t1"] = tc
        elif b:
            print(f"{datetime.datetime.utcfromtimestamp(b['t0']).strftime('%H:%M:%S.%f')[:-3]} {k:4} dur={b['t1']-b['t0']:.3f}s "
                  f"rx={b['rx']/1e9:.3f}GB tx={b['tx']/1e9:.3f}GB peak={b['peak']:.0f}MB/s", flush=True)
            burst[k] = None
    prev, tp = cur, tc
