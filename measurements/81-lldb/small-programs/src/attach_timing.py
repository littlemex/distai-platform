"""Attach-time and slowdown measurement with the SB API.
usage: attach_timing.py PID HOLD_SECONDS [stop_gpu_seconds]
Prints wall-clock (epoch) timestamps for each phase so they can be matched
with the program's own rate log.
"""
import sys, time, lldb
pid = int(sys.argv[1]); hold = float(sys.argv[2])
stopsec = float(sys.argv[3]) if len(sys.argv) > 3 else 0
def w(): return time.time()
def log(m): print(f"wall={w():.3f} {m}", flush=True)
dbg = lldb.SBDebugger.Create(); dbg.SetAsync(True)
L = dbg.GetListener()
def gpu():
    for i in range(dbg.GetNumTargets()):
        t = dbg.GetTargetAtIndex(i)
        if "nvptx" in t.GetTriple(): return t
def drain(until, timeout):
    end = time.time() + timeout; ev = lldb.SBEvent()
    while time.time() < end:
        if L.WaitForEvent(1, ev):
            if lldb.SBProcess.EventIsProcessEvent(ev):
                p = lldb.SBProcess.GetProcessFromEvent(ev)
                log(f"event {p.GetTarget().GetTriple()} {dbg.StateAsCString(lldb.SBProcess.GetStateFromEvent(ev))}")
        if until(): return True
    return False
cpu = dbg.CreateTarget("")
err = lldb.SBError()
t0 = w(); log("attach begin")
proc = cpu.AttachToProcessWithID(L, pid, err)
drain(lambda: proc.GetState() == lldb.eStateStopped, 60)
t1 = w(); log(f"attach cpu stopped dt={t1-t0:.3f}s err={err.GetCString()} threads={proc.GetNumThreads()}")
proc.Continue()
ok = drain(lambda: gpu() is not None, 180); t2 = w()
if not ok:
    log(f"NO gpu target after {t2-t0:.3f}s; cpu state={dbg.StateAsCString(proc.GetState())}; detaching")
    proc.Detach(); drain(lambda: False, 2); log("detached"); import os; os._exit(1)
log(f"gpu target created dt_from_attach={t2-t0:.3f}s")
drain(lambda: gpu().GetProcess().GetState() == lldb.eStateStopped, 90)
t3 = w(); g = gpu().GetProcess()
log(f"gpu stopped dt_from_attach={t3-t0:.3f}s gpu_threads={g.GetNumThreads()} reason={g.GetSelectedThread().GetStopDescription(120)}")
if stopsec:
    log(f"holding GPU+CPU stopped {stopsec}s"); time.sleep(stopsec)
g.Continue()
for _ in range(5):
    drain(lambda: False, 0.5)
    if g.GetState() == lldb.eStateStopped: g.Continue()
    if proc.GetState() == lldb.eStateStopped: proc.Continue()
log(f"attached-running begin cpu={dbg.StateAsCString(proc.GetState())} gpu={dbg.StateAsCString(g.GetState())}")
drain(lambda: False, hold)
log("detach begin")
g.Detach(); proc.Detach()
drain(lambda: False, 1)
log("detached")
import os; os._exit(0)
