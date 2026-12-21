2026-12-21T22:56:20.629+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/bin; exec lldb ./illegal-address-debug'"
2026-12-21T22:56:21.901+09:00    ready=True after 1.272s
2026-12-21T22:56:24.704+09:00  SEND 'breakpoint set -n badStore'
2026-12-21T22:56:25.980+09:00    done=True after 1.276s
2026-12-21T22:56:28.830+09:00  SEND 'run'  (wait for /stop reason = breakpoint/)
2026-12-21T22:56:31.096+09:00    done=True after 2.266s
2026-12-21T22:56:43.329+09:00  SEND 'target list'
2026-12-21T22:56:44.605+09:00    done=True after 1.276s
2026-12-21T22:56:47.324+09:00  SEND 'thread list'
2026-12-21T22:56:48.600+09:00    done=True after 1.276s
2026-12-21T22:56:51.234+09:00  SEND 'frame variable'
2026-12-21T22:56:52.510+09:00    done=True after 1.277s
2026-12-21T22:56:55.361+09:00  SEND 'target select 0'
2026-12-21T22:56:56.637+09:00    done=True after 1.276s
2026-12-21T22:56:59.463+09:00  SEND 'thread list'
2026-12-21T22:57:00.739+09:00    done=True after 1.276s
2026-12-21T22:57:03.260+09:00  SEND 'target select 1'
2026-12-21T22:57:04.537+09:00    done=True after 1.277s
2026-12-21T22:57:07.413+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 05-live-cli.ansi ; same without -e > 05-live-cli.txt
2026-12-21T22:57:21.134+09:00  NOTE continues the 05-live-cli session (GPU target #1 selected)
2026-12-21T22:57:23.956+09:00  KEYS g u i Enter
2026-12-21T22:57:32.111+09:00  CAPTURE tmux capture-pane -e -p -t s > 06-live-gui.ansi ; same without -e > 06-live-gui.txt
