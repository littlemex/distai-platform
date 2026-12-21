2026-12-21T22:52:48.605+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb'"
2026-12-21T22:52:49.877+09:00    ready=True after 1.272s
2026-12-21T22:52:53.032+09:00  SEND 'target create --core /cores/illegal-address.nvcudmp'
2026-12-21T22:52:54.310+09:00    done=True after 1.277s
2026-12-21T22:52:56.858+09:00  KEYS g u i Enter
2026-12-21T22:53:04.935+09:00  CAPTURE tmux capture-pane -e -p -t s > 02-core-gui.ansi ; same without -e > 02-core-gui.txt
2026-12-21T22:53:18.724+09:00  KEYS Tab
2026-12-21T22:53:26.003+09:00  KEYS Tab
(no timestamp)                 KEYS Tab Tab Tab   [sent between 22:53:26 and 22:54:09 while checking which window had focus; logged to a scratch file that was not kept]
2026-12-21T22:54:09.407+09:00  KEYS Down Down Down Down Down Down Down Down Down Down Down Down Down
2026-12-21T22:54:42.490+09:00  KEYS Right
2026-12-21T22:54:52.067+09:00  KEYS Down
2026-12-21T22:55:16.442+09:00  NOTE state after 5 Tab presses in total (focus on Threads), Down x13 (thread #78), Right (expand), Down (frame #0)
2026-12-21T22:55:19.372+09:00  CAPTURE tmux capture-pane -e -p -t s > 03-core-gui-nav.ansi ; same without -e > 03-core-gui-nav.txt
2026-12-21T22:55:21.915+09:00  KEYS Escape
