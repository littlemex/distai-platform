2026-12-21T22:55:31.682+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb'"
2026-12-21T22:55:32.954+09:00    ready=True after 1.271s
2026-12-21T22:55:35.604+09:00  SEND 'target create --core /cores/illegal-address.nvcudmp'
2026-12-21T22:55:36.880+09:00    done=True after 1.276s
2026-12-21T22:55:39.656+09:00  SEND 'thread select 78'
2026-12-21T22:55:40.932+09:00    done=True after 1.276s
2026-12-21T22:55:43.693+09:00  KEYS g u i Enter
2026-12-21T22:55:51.509+09:00  CAPTURE tmux capture-pane -e -p -t s > 04-core-gui-preselect.ansi ; same without -e > 04-core-gui-preselect.txt
