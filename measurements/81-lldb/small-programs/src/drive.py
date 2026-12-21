"""Drive lldb with a command script, in async mode, with explicit waits.

usage: python3 drive.py script.lldbx [exe args...]
Lines:  plain lldb command | @sleep S | @wait_gpu_stop [T] | @wait_cpu_stop [T]
        @wait_gpu_target [T] | @sel gpu|cpu | @mark label | @shell cmd | # comment
Prints every command, its output, and every process state event with a
monotonic timestamp (seconds since start).
"""
import os, subprocess, sys, time
import lldb

T0 = time.monotonic()
def ts(): return f"[{time.monotonic()-T0:8.3f}]"

dbg = lldb.SBDebugger.Create()
dbg.SetAsync(True)
ci = dbg.GetCommandInterpreter()
listener = dbg.GetListener()

def gpu_target():
    for i in range(dbg.GetNumTargets()):
        t = dbg.GetTargetAtIndex(i)
        if t.GetPlatform().GetName() == "nvgpu" or "nvptx" in t.GetTriple():
            return t
    return None

def cpu_target():
    return dbg.GetTargetAtIndex(0) if dbg.GetNumTargets() else None

def pump(first_wait=1):
    ev = lldb.SBEvent()
    got = False
    while listener.WaitForEvent(0 if got else first_wait, ev):
        got = True
        if lldb.SBProcess.EventIsProcessEvent(ev):
            p = lldb.SBProcess.GetProcessFromEvent(ev)
            st = lldb.SBProcess.GetStateFromEvent(ev)
            rs = lldb.SBProcess.GetRestartedFromEvent(ev)
            print(f"{ts()} EVENT target={p.GetTarget().GetTriple()} state={dbg.StateAsCString(st)} restarted={rs}", flush=True)
        else:
            s = lldb.SBStream(); ev.GetDescription(s)
            print(f"{ts()} EVENT {(s.GetData() or '')[:300]}", flush=True)
    drain_stdout()
    return got

def drain_stdout():
    t = cpu_target()
    if t and t.GetProcess().IsValid():
        out = t.GetProcess().GetSTDOUT(65536)
        if out: print(f"{ts()} INFERIOR-STDOUT: {out}", end="", flush=True)

def wait(pred, timeout, what):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        pump()
        if pred():
            print(f"{ts()} OK {what}", flush=True); return True
    print(f"{ts()} TIMEOUT {what} ({timeout}s)", flush=True); return False

def stopped(t):
    return t is not None and t.GetProcess().IsValid() and t.GetProcess().GetState() == lldb.eStateStopped

def run_cmd(c):
    r = lldb.SBCommandReturnObject()
    print(f"{ts()} (lldb) {c}", flush=True)
    ci.HandleCommand(c, r)
    if r.GetOutput(): print(r.GetOutput(), end="" if r.GetOutput().endswith("\n") else "\n")
    if r.GetError(): print(r.GetError(), end="" if r.GetError().endswith("\n") else "\n")
    sys.stdout.flush()

def selframe():
    return dbg.GetSelectedTarget().GetProcess().GetSelectedThread().GetSelectedFrame()

def memvar(space, name, count=8, fmt="x", addr_of=False):
    v = selframe().FindVariable(name)
    if not v.IsValid():
        print(f"{ts()} memvar: no variable {name}"); return
    addr = v.GetLoadAddress() if addr_of else v.GetValueAsUnsigned()
    print(f"{ts()} memvar {name}: addr_of={addr_of} addr={addr:#x} (var value text={v.GetValue()} loc={v.GetLocation()})")
    sp = f"-p {space} " if space else ""
    run_cmd(f"memory read {sp}-s 4 -f {fmt} -c {count} {addr:#x}")

script = open(sys.argv[1]).read().splitlines()
if len(sys.argv) > 2:
    run_cmd("target create " + sys.argv[2])
    if len(sys.argv) > 3:
        run_cmd("settings set target.run-args " + " ".join(sys.argv[3:]))
for line in script:
    line = os.path.expandvars(line.strip())
    if not line or line.startswith("#"): continue
    if line.startswith("@"):
        parts = line[1:].split(None, 1); op = parts[0]; arg = parts[1] if len(parts) > 1 else ""
        if op == "sleep":
            end = time.monotonic() + float(arg)
            while time.monotonic() < end: pump()
        elif op == "wait_gpu_stop": wait(lambda: stopped(gpu_target()), float(arg or 120), "gpu stopped")
        elif op == "wait_cpu_stop": wait(lambda: stopped(cpu_target()), float(arg or 120), "cpu stopped")
        elif op == "wait_gpu_target": wait(lambda: gpu_target() is not None, float(arg or 120), "gpu target exists")
        elif op == "wait_exit": wait(lambda: cpu_target().GetProcess().GetState() in (lldb.eStateExited, lldb.eStateDetached, lldb.eStateInvalid), float(arg or 120), "cpu exited")
        elif op == "run_to_exit":
            end = time.monotonic() + float(arg or 300)
            while time.monotonic() < end:
                pump()
                c = cpu_target(); g = gpu_target()
                if c.GetProcess().GetState() in (lldb.eStateExited, lldb.eStateDetached, lldb.eStateInvalid):
                    print(f"{ts()} OK cpu exited status={c.GetProcess().GetExitStatus()}"); break
                if stopped(g):
                    gp = g.GetProcess(); th = gp.GetSelectedThread()
                    print(f"{ts()} GPU-STOP threads={gp.GetNumThreads()} sel='{th.GetName()}' reason={th.GetStopReason()} desc='{th.GetStopDescription(200)}'")
                    gp.Continue(); continue
                if stopped(c):
                    th = c.GetProcess().GetSelectedThread()
                    print(f"{ts()} CPU-STOP reason={th.GetStopReason()} desc='{th.GetStopDescription(200)}'")
                    c.GetProcess().Continue()
            else:
                print(f"{ts()} TIMEOUT run_to_exit")
        elif op == "cont_all":
            g = gpu_target(); c = cpu_target()
            if stopped(g): print(f"{ts()} continue gpu"); g.GetProcess().Continue(); pump()
            if stopped(c): print(f"{ts()} continue cpu"); c.GetProcess().Continue(); pump()
        elif op == "detach_all":
            g = gpu_target(); c = cpu_target()
            if g: print(f"{ts()} detach gpu -> {g.GetProcess().Detach()}"); pump()
            if c: print(f"{ts()} detach cpu -> {c.GetProcess().Detach()}"); pump()
        elif op == "sel":
            t = gpu_target() if arg == "gpu" else cpu_target()
            if t: dbg.SetSelectedTarget(t); print(f"{ts()} selected {arg}")
            else: print(f"{ts()} no {arg} target")
        elif op == "mark": print(f"{ts()} MARK {arg} wall={time.time():.3f}", flush=True)
        elif op == "shell":
            print(f"{ts()} $ {arg}", flush=True)
            print(subprocess.run(arg, shell=True, capture_output=True, text=True).stdout, flush=True)
        elif op == "py":
            exec(arg)
        drain_stdout()
        continue
    run_cmd(line)
    pump()
pump()
drain_stdout()
print(f"{ts()} END", flush=True)
os._exit(0)
