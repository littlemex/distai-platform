2026-12-21T22:52:48.605+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb'"
2026-12-21T22:52:49.877+09:00    ready=True after 1.272s
2026-12-21T22:52:53.032+09:00  SEND 'target create --core /cores/illegal-address.nvcudmp'
2026-12-21T22:52:54.310+09:00    done=True after 1.277s
2026-12-21T22:52:56.858+09:00  KEYS g u i Enter
2026-12-21T22:53:04.935+09:00  CAPTURE tmux capture-pane -e -p -t s > 02-core-gui.ansi ; same without -e > 02-core-gui.txt
