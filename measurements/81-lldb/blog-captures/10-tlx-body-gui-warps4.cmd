2026-12-21T23:13:36.527+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb -- /root/tlxvenv/bin/python /root/cap/src/tlx_ws.py'"
2026-12-21T23:13:37.798+09:00    ready=True after 1.270s
2026-12-21T23:13:40.386+09:00  SEND 'breakpoint set -n add2_warp_specialized_kernel'
2026-12-21T23:13:41.661+09:00    done=True after 1.275s
2026-12-21T23:13:44.974+09:00  SEND 'run'  (wait for /stop reason = breakpoint/)
2026-12-21T23:13:55.823+09:00    done=True after 10.849s
2026-12-21T23:13:58.626+09:00  SEND 'breakpoint delete -f'
2026-12-21T23:13:59.900+09:00    done=True after 1.275s
2026-12-21T23:14:02.427+09:00  SEND 'breakpoint set -f vector-add2.py -l 89'
2026-12-21T23:14:03.702+09:00    done=True after 1.275s
2026-12-21T23:14:06.346+09:00  SEND 'breakpoint set -f vector-add2.py -l 96'
2026-12-21T23:14:07.622+09:00    done=True after 1.276s
2026-12-21T23:14:10.455+09:00  SEND 'continue'  (wait for /stop reason = breakpoint [23]/)
2026-12-21T23:14:13.480+09:00    done=True after 3.025s
2026-12-21T23:14:16.232+09:00  SEND 'thread list'
2026-12-21T23:14:17.507+09:00    done=True after 1.275s
2026-12-21T23:14:20.263+09:00  SEND 'frame variable'
2026-12-21T23:14:21.538+09:00    done=True after 1.275s
2026-12-21T23:14:24.049+09:00  SEND 'register read PC'
2026-12-21T23:14:25.324+09:00    done=True after 1.275s
2026-12-21T23:14:27.872+09:00  SEND 'disassemble -p -c 6'
2026-12-21T23:14:29.401+09:00    done=True after 1.528s
2026-12-21T23:14:32.168+09:00  SEND 'thread select 481'
2026-12-21T23:14:33.443+09:00    done=True after 1.276s
2026-12-21T23:14:36.385+09:00  SEND 'register read PC'
2026-12-21T23:14:37.661+09:00    done=True after 1.275s
2026-12-21T23:14:40.392+09:00  SEND 'disassemble -p -c 6'
2026-12-21T23:14:41.922+09:00    done=True after 1.529s
2026-12-21T23:14:44.493+09:00  SEND 'thread select 1'
2026-12-21T23:14:45.767+09:00    done=True after 1.274s
2026-12-21T23:14:48.587+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 09-tlx-body-cli.ansi ; same without -e > 09-tlx-body-cli.txt
2026-12-21T23:15:11.635+09:00  NOTE continues the 09-tlx-body-cli session
2026-12-21T23:15:14.331+09:00  SEND 'thread select 33'
2026-12-21T23:15:15.606+09:00    done=True after 1.275s
2026-12-21T23:15:18.345+09:00  KEYS g u i Enter
2026-12-21T23:15:27.295+09:00  CAPTURE tmux capture-pane -e -p -t s > 10-tlx-body-gui-default.ansi ; same without -e > 10-tlx-body-gui-default.txt
2026-12-21T23:15:35.428+09:00  KEYS Escape
2026-12-21T23:15:42.866+09:00  SEND 'thread select 481'  (wait for /thread #481/)
2026-12-21T23:15:44.123+09:00    done=True after 1.257s
2026-12-21T23:15:46.669+09:00  KEYS g u i Enter
2026-12-21T23:15:55.456+09:00  CAPTURE tmux capture-pane -e -p -t s > 10-tlx-body-gui-warps4.ansi ; same without -e > 10-tlx-body-gui-warps4.txt
