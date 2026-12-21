"""Split a bench rate log into phases by the lldb wall timestamps."""
import re, statistics, sys
prog, lldbl = sys.argv[1], sys.argv[2]
rates = [(float(m.group(1)), float(m.group(2))) for m in
         (re.search(r"wall=([\d.]+) rate=([\d.]+)", l) for l in open(prog)) if m]
ev = {}
for l in open(lldbl):
    m = re.match(r"wall=([\d.]+) (.*)", l)
    if not m: continue
    t, msg = float(m.group(1)), m.group(2)
    for k in ("attach begin", "attached-running begin", "detach begin", "detached", "holding"):
        if msg.startswith(k) and k not in ev: ev[k] = t
def ph(a, b):
    xs = [r for t, r in rates if a + 1.0 <= t <= b]   # each sample covers the second before t
    return (statistics.mean(xs), min(xs), max(xs), len(xs)) if xs else None
before = ph(rates[0][0], ev["attach begin"])
during = ph(ev["attached-running begin"], ev["detach begin"])
after = ph(ev["detached"], rates[-1][0])
for name, v in (("before", before), ("attached-running", during), ("after-detach", after)):
    print(f"{name:18s} mean={v[0]:.1f} min={v[1]:.1f} max={v[2]:.1f} n={v[3]} launches/s" if v else f"{name}: none")
if before and during:
    print(f"ratio attached/before = {during[0]/before[0]:.4f}  slowdown = {before[0]/during[0]:.4f}x")
gap = [(t, r) for t, r in rates if ev["attach begin"] <= t <= ev["attached-running begin"] + 1.5]
print("samples around attach:", [(round(t - ev['attach begin'], 2), r) for t, r in gap])
