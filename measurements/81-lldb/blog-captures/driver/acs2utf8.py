"""Derive NAME.box.ansi / NAME.box.txt from NAME.ansi: replace the DEC line-drawing
characters that ncurses selects with SO (0x0E) ... SI (0x0F) by their Unicode box
characters. Escape sequences and all other characters are left unchanged."""
import re, sys
ACS = dict(zip("jklmnqtuvwx`a~", "┘┐┌└┼─├┤┴┬│◆▒·"))
TOK = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b.|.", re.S)
for p in sys.argv[1:]:
    s = open(p, encoding="utf-8").read()
    out, on = [], False
    for m in TOK.finditer(s):
        t = m.group(0)
        if t == "\x0e": on = True; continue
        if t == "\x0f": on = False; continue
        out.append(ACS.get(t, t) if on and len(t) == 1 else t)
    b = "".join(out)
    base = p[:-5]
    open(base + ".box.ansi", "w", encoding="utf-8").write(b)
    open(base + ".box.txt", "w", encoding="utf-8").write(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", b))
