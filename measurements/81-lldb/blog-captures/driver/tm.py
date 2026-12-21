#!/usr/bin/env python3
"""Drive one tmux session (name "s") holding LLDB, and capture its pane.

  tm.py start NAME 'shell command'          new 200x50 session, log the command
  tm.py send NAME 'text' [REGEX] [TIMEOUT]   type text + Enter; wait for REGEX to
                                            appear once more in the scrollback
                                            (default: an idle "(lldb)" prompt)
  tm.py keys NAME KEY... [--wait S]          send raw tmux key names (no Enter)
  tm.py cap NAME [--hist]                   write NAME.ansi (-e) and NAME.txt;
                                            --hist includes the whole scrollback
  tm.py note NAME 'text'                    append a note to NAME.cmd
Every action is appended to /root/cap/out/NAME.cmd with a JST timestamp.
"""
import datetime, os, re, subprocess, sys, time
os.environ["LANG"] = "C.UTF-8"

OUT = "/root/cap/out"
JST = datetime.timezone(datetime.timedelta(hours=9))


def now():
    return datetime.datetime.now(JST).isoformat(timespec="milliseconds")


def log(name, line):
    with open(f"{OUT}/{name}.cmd", "a") as f:
        f.write(f"{now()}  {line}\n")


def tmux(*a, capture=False):
    r = subprocess.run(["tmux", "-u", *a], check=True, text=True,
                       stdout=subprocess.PIPE if capture else None)
    return r.stdout if capture else None


def pane(hist=True, esc=False):
    a = ["capture-pane", "-p", "-t", "s"]
    if esc:
        a.append("-e")
    if hist:
        a += ["-S", "-", "-E", "-"]
    return tmux(*a, capture=True)


def idle_prompt():
    # LLDB 22 draws a status line on the last row, so the prompt is not the
    # last non-empty line: accept a bare prompt followed by at most one line.
    lines = [l.rstrip() for l in pane(hist=False).splitlines() if l.strip()]
    idx = [i for i, l in enumerate(lines) if l.startswith("(lldb)")]
    return bool(idx) and lines[idx[-1]] == "(lldb)" and len(lines) - idx[-1] - 1 <= 1


def wait(name, regex, before, timeout, t0):
    end = t0 + timeout
    last, stable = None, 0
    while time.monotonic() < end:
        time.sleep(0.25)
        if regex is None:
            cur = pane(hist=False)
            if idle_prompt() and cur == last:
                stable += 1
                if stable >= 4:
                    return True
            else:
                stable = 0
            last = cur
        else:
            if len(re.findall(regex, pane(), re.M)) > before:
                time.sleep(1.0)
                return True
    return False


def main():
    op, name = sys.argv[1], sys.argv[2]
    if op == "start":
        cmd = sys.argv[3]
        tmux("kill-server") if subprocess.run(["tmux", "has-session", "-t", "s"],
                                              stderr=subprocess.DEVNULL).returncode == 0 else None
        tmux("new-session", "-d", "-s", "s", "-x", "200", "-y", "50", cmd)
        log(name, f"START tmux new -d -s s -x 200 -y 50 {cmd!r}")
        t0 = time.monotonic()
        ok = wait(name, None, 0, 60, t0)
        log(name, f"  ready={ok} after {time.monotonic()-t0:.3f}s")
    elif op == "send":
        text = sys.argv[3]
        regex = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else None
        timeout = float(sys.argv[5]) if len(sys.argv) > 5 else 120
        before = len(re.findall(regex, pane(), re.M)) if regex else 0
        log(name, f"SEND {text!r}" + (f"  (wait for /{regex}/)" if regex else ""))
        t0 = time.monotonic()
        tmux("send-keys", "-t", "s", "-l", text)
        tmux("send-keys", "-t", "s", "Enter")
        ok = wait(name, regex, before, timeout, t0)
        log(name, f"  done={ok} after {time.monotonic()-t0:.3f}s")
        print(f"done={ok} {time.monotonic()-t0:.3f}s")
    elif op == "keys":
        args = sys.argv[3:]
        w = 1.5
        if "--wait" in args:
            i = args.index("--wait"); w = float(args[i + 1]); del args[i:i + 2]
        log(name, f"KEYS {' '.join(args)}")
        for k in args:
            tmux("send-keys", "-t", "s", k)
            time.sleep(0.3)
        time.sleep(w)
    elif op == "cap":
        hist = "--hist" in sys.argv
        with open(f"{OUT}/{name}.ansi", "w") as f:
            f.write(pane(hist=hist, esc=True))
        with open(f"{OUT}/{name}.txt", "w") as f:
            f.write(pane(hist=hist))
        log(name, f"CAPTURE tmux capture-pane -e -p -t s{' -S - -E -' if hist else ''} > {name}.ansi ; same without -e > {name}.txt")
    elif op == "note":
        log(name, "NOTE " + sys.argv[3])
    elif op == "show":
        sys.stdout.write(pane(hist="--hist" in sys.argv))


if __name__ == "__main__":
    main()
