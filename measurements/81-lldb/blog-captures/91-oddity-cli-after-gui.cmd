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
2026-12-21T23:03:24.107+09:00  NOTE continues the 07/08 session after leaving gui
2026-12-21T23:03:26.827+09:00  SEND 'breakpoint delete -f'
2026-12-21T23:05:26.968+09:00    done=False after 120.140s
2026-12-21T23:05:29.966+09:00  SEND 'breakpoint set -f vector-add2.py -l 89'
2026-12-21T23:07:30.110+09:00    done=False after 120.143s
2026-12-21T23:07:33.111+09:00  SEND 'breakpoint set -f vector-add2.py -l 96'
2026-12-21T23:09:33.309+09:00    done=False after 120.197s
2026-12-21T23:09:35.965+09:00  SEND 'continue'  (wait for /stop reason = breakpoint [23]/)
2026-12-21T23:09:38.991+09:00    done=True after 3.026s
2026-12-21T23:12:13.158+09:00  SEND 'thread list'  (wait for /^Process 1 stopped/)
2026-12-21T23:12:14.414+09:00    done=True after 1.256s
2026-12-21T23:12:25.149+09:00  SEND "script print([t.GetIndexID() for t in lldb.process if t.GetStopDescription(40).startswith('breakpoint 3')][:3])"  (wait for /^\[[0-9]/)
2026-12-21T23:12:27.416+09:00    done=True after 2.267s
2026-12-21T23:12:38.437+09:00  SEND 'frame variable'  (wait for /frame variable/)
2026-12-21T23:12:48.535+09:00    done=False after 10.098s
2026-12-21T23:12:51.438+09:00  SEND 'register read PC'  (wait for /^ +PC = /)
2026-12-21T23:12:52.694+09:00    done=True after 1.256s
2026-12-21T23:12:55.592+09:00  SEND 'thread select 481'  (wait for /thread #481/)
2026-12-21T23:12:56.849+09:00    done=True after 1.257s
2026-12-21T23:12:59.483+09:00  SEND 'register read PC'  (wait for /^ +PC = /)
2026-12-21T23:13:00.740+09:00    done=True after 1.257s
2026-12-21T23:13:03.498+09:00  SEND 'disassemble -p -c 6'  (wait for /^-> /)
2026-12-21T23:13:05.007+09:00    done=True after 1.509s
2026-12-21T23:13:07.541+09:00  SEND 'thread select 1'  (wait for /thread #1,/)
2026-12-21T23:13:08.798+09:00    done=True after 1.257s
2026-12-21T23:13:11.300+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 09-tlx-body-cli.ansi ; same without -e > 09-tlx-body-cli.txt
