import re, statistics, sys
b, a = sys.argv[1], sys.argv[2]
rates = [(float(m.group(1)), float(m.group(2))) for m in (re.search(r"wall=([\d.]+) rate=([\d.]+)", l) for l in open(b)) if m]
mk = {m.group(1): float(m.group(2)) for m in (re.search(r"MARK (\S+) wall=([\d.]+)", l) for l in open(a)) if m}
def ph(x, y):
    v = [r for t, r in rates if x + 1 <= t <= y]
    return f"mean={statistics.mean(v):.1f} min={min(v):.1f} max={max(v):.1f} n={len(v)}" if v else "none"
print("B before A starts :", ph(rates[0][0], rates[0][0] + 14))
print("B while A held    :", ph(mk["hold-begin"], mk["hold-end"]))
print("B after A resumed :", ph(mk["hold-end"] + 3, mk["end"]))
