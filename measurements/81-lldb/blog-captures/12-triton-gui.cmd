2026-12-21T23:16:19.063+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb -- python3 /root/cap/src/tri_add.py 3'"
2026-12-21T23:16:20.334+09:00    ready=True after 1.270s
2026-12-21T23:16:22.998+09:00  SEND 'breakpoint set -f tri_add.py -l 11'
2026-12-21T23:16:24.272+09:00    done=True after 1.275s
2026-12-21T23:16:27.031+09:00  SEND 'run'  (wait for /stop reason = breakpoint/)
2026-12-21T23:16:36.374+09:00    done=True after 9.342s
2026-12-21T23:16:38.925+09:00  SEND 'target list'
2026-12-21T23:16:40.199+09:00    done=True after 1.274s
2026-12-21T23:16:42.765+09:00  SEND 'thread list'
2026-12-21T23:16:44.040+09:00    done=True after 1.275s
2026-12-21T23:16:46.483+09:00  SEND 'frame variable'
2026-12-21T23:16:47.759+09:00    done=True after 1.275s
2026-12-21T23:16:50.480+09:00  SEND 'register read PC'
2026-12-21T23:16:51.754+09:00    done=True after 1.275s
2026-12-21T23:16:54.608+09:00  SEND 'disassemble -p -c 8'
2026-12-21T23:16:56.137+09:00    done=True after 1.528s
2026-12-21T23:16:58.913+09:00  SEND 'source info'
2026-12-21T23:17:00.188+09:00    done=True after 1.275s
2026-12-21T23:17:02.676+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 11-triton-cli.ansi ; same without -e > 11-triton-cli.txt
2026-12-21T23:17:16.021+09:00  NOTE continues the 11-triton-cli session
2026-12-21T23:17:18.794+09:00  KEYS g u i Enter
2026-12-21T23:17:27.700+09:00  CAPTURE tmux capture-pane -e -p -t s > 12-triton-gui.ansi ; same without -e > 12-triton-gui.txt
2026-12-21T23:17:35.570+09:00  KEYS Escape
