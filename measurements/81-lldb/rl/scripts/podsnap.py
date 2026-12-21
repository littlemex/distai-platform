#!/usr/bin/env python3
"""podsnap: one command for "what are the trainer and the rollout processes of this Pod doing,
on the CPU and on the GPU".

Runs INSIDE a miles Ray worker Pod (needs CAP_SYS_PTRACE, py-spy, and the LLDB build with the
NVIDIA GPU plugin; its Python module must be importable, e.g. PYTHONPATH=$(lldb -P)).

  podsnap.py list                           # roles, pids, GPUs, thread counts
  podsnap.py pyspy  [--role R] [--out DIR]  # py-spy dump --nonblocking of every matching process
  podsnap.py lldb --no-gpu [--pid P] [--hold S] [--out DIR]
                                            # attach, CPU threads + bt all + image list, detach
                                            # without ever continuing (--hold: stay stopped S s)
  podsnap.py lldb   [--pid P] [--out DIR]   # same, then continue and wait for the GPU target to
                                            # list kernels/warps (see the warning below)
  podsnap.py resample --pid P --n 20 --interval 1 [--out DIR]
                                            # thinned look: n x (attach, stacks, detach), no continue
  podsnap.py sample --pid P --n 20 --interval 1 [--gpu] [--out DIR]
                                            # stay attached; every interval: interrupt, CPU bt
                                            # (+ GPU summary), continue  [unsafe, see below]
  podsnap.py pysample --pid P --n 20 --interval 1 [--out DIR]   # same cadence with py-spy

Roles (from /proc/<pid>/cmdline): trainer = ray::MegatronTrainRayActor, rollout = sglang::scheduler
(the process that owns the GPU in each SGLang engine), engine = ray::SGLangEngine (its Ray actor),
manager = ray::RolloutManager, router = sglang::router.
Every phase is timed (monotonic seconds) so the cost of looking can be read next to the job's own
step times.

Warning (measured on g7.48xlarge / sm_120 with clayborg/llvm-project ebc66f26, driver CUDA 13.2):
  * The GPU side only reports contexts for processes started with CUDA_MODULE_LOADING=EAGER and
    CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1, but in such a process ANY attach, even CPU-only
    without continue, makes the driver load libcudadebugger after the detach (8 of 8 processes),
    and a process that then makes a CUDA call blocks forever in it (cudaGetDevice ->
    libcudadebugger pthread_cond_wait; seen for a scheduler and for trainer rank 0).
    The GPU target of a busy miles trainer or SGLang scheduler never stopped within 60 s.
  * For processes started the default (lazy) way, lldb --no-gpu / resample are safe: the process
    keeps running and libcudadebugger is never loaded. Use only those on a job you want to keep.
"""
import argparse, collections, json, os, re, subprocess, sys, time

ROLES = [("trainer", re.compile(r"^ray::MegatronTrainRayActor")),
         ("rollout", re.compile(r"^sglang::scheduler")),
         ("engine", re.compile(r"^ray::SGLangEngine")),
         ("manager", re.compile(r"^ray::RolloutManager")),
         ("router", re.compile(r"^sglang::router"))]
T0 = time.monotonic()


def ts():
    return round(time.monotonic() - T0, 3)


def log(*a):
    print(f"[{ts():9.3f}]", *a, flush=True)


def discover():
    gpu_of = {}
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,gpu_uuid,used_memory",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout
        idx = {}
        for l in subprocess.run(["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader"],
                                capture_output=True, text=True).stdout.splitlines():
            i, u = [x.strip() for x in l.split(",")]
            idx[u] = i
        for l in out.splitlines():
            pid, uuid, mem = [x.strip() for x in l.split(",")]
            gpu_of.setdefault(int(pid), []).append(f"gpu{idx.get(uuid, '?')}:{mem}MiB")
    except Exception as e:  # nvidia-smi pids are host pids under some runtimes; we report what we get
        log("nvidia-smi:", e)
    procs = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            cmd = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
            st = open(f"/proc/{d}/status").read()
        except OSError:
            continue
        if "State:\tZ" in st or not cmd:
            continue
        for role, rx in ROLES:
            if rx.search(cmd):
                nthreads = int(re.search(r"Threads:\s+(\d+)", st).group(1))
                procs.append({"role": role, "pid": int(d), "threads": nthreads, "cmd": cmd[:120],
                              "gpus": gpu_of.get(int(d), [])})
                break
    return sorted(procs, key=lambda p: ([r for r, _ in ROLES].index(p["role"]), p["pid"]))


def pyspy(pid, native=False):
    t = ts()
    args = ["py-spy", "dump", "--nonblocking", "--pid", str(pid)] + (["--native"] if native else [])
    r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    return {"t_start": t, "elapsed_s": round(ts() - t, 3), "rc": r.returncode, "out": r.stdout + r.stderr}


# ----------------------------------------------------------------------------- lldb
def lldb_mod():
    try:
        import lldb  # noqa
    except ImportError:
        lp = subprocess.run([os.environ.get("LLDB", "lldb"), "-P"], capture_output=True, text=True).stdout.strip()
        sys.path.insert(0, lp)
        import lldb  # noqa
    return lldb


class Session:
    def __init__(self):
        self.lldb = lldb = lldb_mod()
        self.dbg = lldb.SBDebugger.Create()
        self.dbg.SetAsync(True)
        self.ci = self.dbg.GetCommandInterpreter()
        self.listener = self.dbg.GetListener()
        self.events = []

    def pump(self, wait=0.2):
        lldb = self.lldb
        ev = lldb.SBEvent()
        # WaitForEvent takes whole seconds; poll with 0 and sleep in between for sub-second waits.
        end = time.monotonic() + wait
        got = False
        while True:
            if not self.listener.WaitForEvent(0, ev):
                if got or time.monotonic() >= end:
                    break
                time.sleep(0.02)
                continue
            got = True
            if lldb.SBProcess.EventIsProcessEvent(ev):
                p = lldb.SBProcess.GetProcessFromEvent(ev)
                st = self.dbg.StateAsCString(lldb.SBProcess.GetStateFromEvent(ev))
                self.events.append((ts(), p.GetTarget().GetTriple(), st))

    def cpu(self):
        return self.dbg.GetTargetAtIndex(0) if self.dbg.GetNumTargets() else None

    def gpu(self):
        for i in range(self.dbg.GetNumTargets()):
            t = self.dbg.GetTargetAtIndex(i)
            if t.GetPlatform().GetName() == "nvgpu" or "nvptx" in t.GetTriple():
                return t
        return None

    def stopped(self, t):
        return t is not None and t.GetProcess().IsValid() and t.GetProcess().GetState() == self.lldb.eStateStopped

    def wait(self, pred, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.pump()
            if pred():
                return True
        return False

    def cmd(self, c, target=None):
        if target is not None:
            self.dbg.SetSelectedTarget(target)
        r = self.lldb.SBCommandReturnObject()
        self.ci.HandleCommand(c, r)
        return (r.GetOutput() or "") + (r.GetError() or "")

    # --- the three observations
    def cpu_threads(self):
        p = self.cpu().GetProcess()
        th = []
        for i in range(p.GetNumThreads()):
            t = p.GetThreadAtIndex(i)
            frames = []
            for j in range(min(t.GetNumFrames(), 12)):
                f = t.GetFrameAtIndex(j)
                frames.append(f"{f.GetModule().GetFileSpec().GetFilename()}`{f.GetFunctionName() or hex(f.GetPC())}")
            th.append({"tid": t.GetThreadID(), "name": t.GetName(), "frames": frames})
        return th

    def gpu_summary(self, text):
        # thread list on the GPU target groups threads: "N thread(s): blockIdx(...) threadIdx(...)" then
        # "    module`kernel(args) at file:line"
        kernels = collections.Counter()
        reasons = collections.Counter()
        lines = text.splitlines()
        for i, l in enumerate(lines):
            m = re.match(r"\s*\*?\s*(\d+) thread\(s\)", l)
            if m and i + 1 < len(lines):
                k = lines[i + 1].strip()
                k = re.sub(r"\(.*", "", k.split("`", 1)[-1]) if "`" in k else k
                kernels[k[:160]] += int(m.group(1))
            m = re.search(r"stop reason = ([^,\n]+)", l)
            if m:
                reasons[m.group(1)[:80]] += 1
        return {"kernels": dict(kernels.most_common(20)), "stop_reasons": dict(reasons)}


def lldb_snapshot(pid, gpu=True, gpu_timeout=60, out=None, hold=0.0, light=False):
    s = Session()
    rec = {"pid": pid, "t": {}}
    rec["t"]["attach_start"] = ts()
    err = s.lldb.SBError()
    s.cpu_target = s.dbg.CreateTarget("")
    s.cpu_target.Attach(s.lldb.SBAttachInfo(pid), err)
    if not s.wait(lambda: s.stopped(s.cpu()), 60):
        rec["error"] = f"cpu did not stop: {err}"
        return rec
    rec["t"]["cpu_stopped"] = ts()
    rec["cpu_threads"] = s.cpu_threads()
    rec["thread_names"] = dict(collections.Counter(re.sub(r"\d+", "#", t["name"] or "?") for t in rec["cpu_threads"]))
    rec["t"]["cpu_collected"] = ts()
    raw = {} if light else {"cpu_bt_all": s.cmd("bt all", s.cpu()), "image_list": s.cmd("image list -b", s.cpu())}
    rec["modules"] = sorted({l.split()[-1] for l in raw.get("image_list", "").splitlines() if l.strip()})
    rec["t"]["cpu_bt_done"] = ts()
    if hold and not gpu:
        # keep the process stopped (no continue) to see what the rest of the job does meanwhile
        time.sleep(hold)
        rec["t"]["hold_end"] = ts()
    if gpu:
        s.cpu().GetProcess().Continue()
        rec["t"]["cpu_continued"] = ts()
        if s.wait(lambda: s.gpu() is not None, gpu_timeout):
            rec["t"]["gpu_target"] = ts()
            if s.wait(lambda: s.stopped(s.gpu()), gpu_timeout):
                rec["t"]["gpu_stopped"] = ts()
                raw["gpu_thread_list"] = s.cmd("thread list", s.gpu())
                raw["gpu_bt"] = s.cmd("bt", s.gpu())
                rec["gpu"] = s.gpu_summary(raw["gpu_thread_list"])
                rec["t"]["gpu_collected"] = ts()
            else:
                rec["gpu_error"] = "gpu target never stopped"
        else:
            rec["gpu_error"] = f"no gpu target within {gpu_timeout}s"
    for t in (s.gpu(), s.cpu()):
        if t is not None and t.GetProcess().IsValid():
            t.GetProcess().Detach()
            s.pump(0.5)
    rec["t"]["detached"] = ts()
    rec["events"] = s.events
    rec["attach_to_detach_s"] = round(rec["t"]["detached"] - rec["t"]["attach_start"], 3)
    if out:
        base = os.path.join(out, f"lldb-{pid}")
        json.dump(rec, open(base + ".json", "w"), indent=1, default=str)
        for k, v in raw.items():
            open(f"{base}.{k}.txt", "w").write(v)
    return rec


def lldb_sample(pid, n, interval, gpu, out):
    s = Session()
    rows = []
    err = s.lldb.SBError()
    s.dbg.CreateTarget("").Attach(s.lldb.SBAttachInfo(pid), err)
    t_attach = ts()
    s.wait(lambda: s.stopped(s.cpu()), 60)
    log("attached", pid, "cpu stopped after", round(ts() - t_attach, 3))
    s.cpu().GetProcess().Continue()
    if gpu:
        s.wait(lambda: s.gpu() is not None, 60)
        s.wait(lambda: s.stopped(s.gpu()), 60)
        log("gpu target up and stopped after", round(ts() - t_attach, 3))
        s.gpu().GetProcess().Continue(); s.pump()
    for i in range(n):
        time.sleep(interval)
        row = {"i": i, "t0": ts()}
        cp = s.cpu().GetProcess()
        cp.Stop()
        s.wait(lambda: s.stopped(s.cpu()), 30)
        row["cpu_stopped"] = ts()
        ths = s.cpu_threads()
        row["main_top"] = ths[0]["frames"][:6] if ths else []
        row["n_threads"] = len(ths)
        row["busy"] = [t["name"] for t in ths if t["frames"] and not re.search(
            r"(poll|epoll_wait|futex|nanosleep|pthread_cond|sem_wait|select|recv|accept|read)$|syscall$",
            t["frames"][0])][:12]
        if gpu and s.gpu() is not None:
            gp = s.gpu().GetProcess()
            if not s.stopped(s.gpu()):
                gp.Stop()
                s.wait(lambda: s.stopped(s.gpu()), 30)
            row["gpu_stopped"] = ts()
            row["gpu"] = s.gpu_summary(s.cmd("thread list", s.gpu()))
            gp.Continue(); s.pump(0.05)
        cp.Continue(); s.pump(0.05)
        row["resumed"] = ts()
        row["paused_s"] = round(row["resumed"] - row["t0"], 3)
        rows.append(row)
        log(f"sample {i}: paused {row['paused_s']}s threads={row['n_threads']} main={row['main_top'][:2]} "
            f"gpu={list(row.get('gpu', {}).get('kernels', {}).items())[:2]}")
    for t in (s.gpu(), s.cpu()):
        if t is not None and t.GetProcess().IsValid():
            t.GetProcess().Detach(); s.pump(0.5)
    res = {"pid": pid, "attach_s": t_attach, "end_s": ts(), "rows": rows, "events": s.events}
    if out:
        json.dump(res, open(os.path.join(out, f"sample-{pid}.json"), "w"), indent=1, default=str)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["list", "pyspy", "lldb", "sample", "resample", "pysample"])
    ap.add_argument("--hold", type=float, default=0.0)
    ap.add_argument("--role", action="append")
    ap.add_argument("--pid", type=int, action="append")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--gpu", action="store_true")
    ap.add_argument("--no-gpu", action="store_true")
    ap.add_argument("--native", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    procs = discover()
    sel = [p for p in procs if (not a.role or p["role"] in a.role) and (not a.pid or p["pid"] in a.pid)]
    known = {p["pid"] for p in procs}
    sel += [{"pid": pid, "role": "other", "threads": None, "gpus": [], "cmd": ""} for pid in (a.pid or []) if pid not in known]
    if a.mode == "list":
        for p in procs:
            print(f"{p['role']:8} pid={p['pid']:<7} threads={p['threads']:<4} gpus={','.join(p['gpus']) or '-':20} {p['cmd']}")
        return
    if a.mode == "pyspy":
        for p in sel:
            r = pyspy(p["pid"], a.native)
            log(f"py-spy {p['role']} {p['pid']}: {r['elapsed_s']}s rc={r['rc']}")
            print(r["out"])
            if a.out:
                open(os.path.join(a.out, f"pyspy-{p['role']}-{p['pid']}.txt"), "w").write(r["out"])
        return
    if a.mode == "lldb":
        summary = []
        for p in sel:
            log(f"lldb attach {p['role']} {p['pid']}")
            r = lldb_snapshot(p["pid"], gpu=not a.no_gpu, out=a.out, hold=a.hold)
            r["role"] = p["role"]
            log(f"  attach->detach {r.get('attach_to_detach_s')}s  threads={len(r.get('cpu_threads', []))} "
                f"names={r.get('thread_names')}  gpu={r.get('gpu', r.get('gpu_error'))}  t={r['t']}")
            summary.append({k: r.get(k) for k in ("role", "pid", "attach_to_detach_s", "t", "thread_names", "gpu", "gpu_error")})
        if a.out:
            json.dump(summary, open(os.path.join(a.out, "lldb-summary.json"), "w"), indent=1, default=str)
        return
    if a.mode == "resample":
        # thinned observation without continue: n x (attach, 12-frame stacks of all threads, detach)
        rows = []
        for i in range(a.n):
            time.sleep(a.interval)
            for pid in a.pid:
                r = lldb_snapshot(pid, gpu=False, light=True)
                t = r["t"]
                main = next((th for th in r.get("cpu_threads", []) if th["tid"] == pid), None)
                rows.append({"i": i, "pid": pid, "t": t, "attach_to_detach_s": r.get("attach_to_detach_s"),
                             "stop_s": round(t.get("cpu_stopped", t["attach_start"]) - t["attach_start"], 3),
                             "nthreads": len(r.get("cpu_threads", [])), "main": main and main["frames"][:6],
                             "error": r.get("error")})
                log(f"resample {i} pid {pid}: attach->detach {r.get('attach_to_detach_s')}s stop {rows[-1]['stop_s']}s")
        if a.out:
            json.dump(rows, open(os.path.join(a.out, "resample.json"), "w"), indent=1, default=str)
        return
    if a.mode == "sample":
        for pid in a.pid:
            lldb_sample(pid, a.n, a.interval, a.gpu, a.out)
        return
    if a.mode == "pysample":
        rows = []
        for i in range(a.n):
            time.sleep(a.interval)
            for pid in a.pid:
                r = pyspy(pid)
                rows.append({"i": i, "pid": pid, **{k: r[k] for k in ("t_start", "elapsed_s", "rc")},
                             "top": [l.strip() for l in r["out"].splitlines() if l.strip().startswith(("Thread", "  "))][:8]})
                log(f"pysample {i} pid {pid}: {r['elapsed_s']}s")
        if a.out:
            json.dump(rows, open(os.path.join(a.out, "pysample.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
