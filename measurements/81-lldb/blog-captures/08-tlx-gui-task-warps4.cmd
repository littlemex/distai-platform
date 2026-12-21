2026-12-21T22:58:01.122+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb -- /root/tlxvenv/bin/python /root/cap/src/tlx_ws.py'"
2026-12-21T22:58:02.394+09:00    ready=True after 1.272s
2026-12-21T22:58:05.325+09:00  SEND 'breakpoint set -n add2_warp_specialized_kernel'
2026-12-21T22:58:06.601+09:00    done=True after 1.276s
2026-12-21T22:58:09.393+09:00  SEND 'run'  (wait for /stop reason = breakpoint/)
2026-12-21T22:58:22.299+09:00    done=True after 12.906s
2026-12-21T22:58:35.717+09:00  SEND 'target list'
2026-12-21T22:58:36.993+09:00    done=True after 1.276s
2026-12-21T22:58:39.780+09:00  SEND 'thread list'
2026-12-21T22:58:41.055+09:00    done=True after 1.276s
2026-12-21T22:58:43.845+09:00  SEND 'frame variable'
2026-12-21T22:58:45.120+09:00    done=True after 1.275s
2026-12-21T22:58:47.681+09:00  SEND 'register read PC R0 R1 R2 R3 UR4'
2026-12-21T22:58:48.957+09:00    done=True after 1.276s
2026-12-21T22:58:51.705+09:00  SEND 'disassemble -p -c 12'
2026-12-21T22:58:53.236+09:00    done=True after 1.531s
2026-12-21T22:58:56.091+09:00  SEND 'source list'
2026-12-21T22:58:57.368+09:00    done=True after 1.277s
2026-12-21T22:59:13.635+09:00  SEND 'source list -l 69 -c 18'
2026-12-21T22:59:14.911+09:00    done=True after 1.276s
2026-12-21T22:59:17.791+09:00  SEND "script print([t.GetIndexID() for t in lldb.process if t.GetName().startswith('blockIdx(x=0 y=0 z=0) threadIdx(x=128 ')])"  (wait for /^\[/)
2026-12-21T22:59:19.048+09:00    done=True after 1.257s
2026-12-21T22:59:29.496+09:00  SEND 'thread select 161'
2026-12-21T22:59:30.772+09:00    done=True after 1.276s
2026-12-21T22:59:33.263+09:00  SEND 'frame variable'
2026-12-21T22:59:34.539+09:00    done=True after 1.276s
2026-12-21T22:59:37.363+09:00  SEND 'register read PC R0 R1 R2 R3 UR4'
2026-12-21T22:59:38.639+09:00    done=True after 1.276s
2026-12-21T22:59:41.415+09:00  SEND 'disassemble -p -c 12'
2026-12-21T22:59:42.945+09:00    done=True after 1.530s
2026-12-21T22:59:45.744+09:00  SEND 'source list -l 69 -c 6'
2026-12-21T22:59:47.021+09:00    done=True after 1.277s
2026-12-21T22:59:49.744+09:00  SEND 'thread select 1'
2026-12-21T22:59:51.021+09:00    done=True after 1.277s
2026-12-21T22:59:53.627+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 07-tlx-cli.ansi ; same without -e > 07-tlx-cli.txt
2026-12-21T23:00:10.529+09:00  NOTE continues the 07-tlx-cli session; thread #1 (threadIdx 96, default task) selected
2026-12-21T23:00:13.520+09:00  KEYS g u i Enter
2026-12-21T23:00:22.665+09:00  CAPTURE tmux capture-pane -e -p -t s > 08-tlx-gui-task-default.ansi ; same without -e > 08-tlx-gui-task-default.txt
2026-12-21T23:00:31.028+09:00  KEYS Escape
2026-12-21T23:00:38.575+09:00  SEND 'thread select 161'
2026-12-21T23:02:38.639+09:00    done=False after 120.064s
2026-12-21T23:02:41.455+09:00  KEYS g u i Enter
2026-12-21T23:02:50.471+09:00  CAPTURE tmux capture-pane -e -p -t s > 08-tlx-gui-task-warps4.ansi ; same without -e > 08-tlx-gui-task-warps4.txt
2026-12-21T23:03:14.531+09:00  NOTE the 'thread select 161' SEND above was typed right after leaving gui; the idle-prompt wait timed out (120 s) although the command had run (status line shows Thread 0x00a1 = #161)
