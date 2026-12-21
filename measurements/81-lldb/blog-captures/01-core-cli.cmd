2026-12-21T22:49:51.789+09:00  START tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; cd /root/cap/src; exec lldb'"
2026-12-21T22:49:53.060+09:00    ready=True after 1.271s
2026-12-21T22:49:56.080+09:00  SEND 'target create --core /cores/illegal-address.nvcudmp'
2026-12-21T22:49:57.355+09:00    done=True after 1.275s
2026-12-21T22:50:00.149+09:00  SEND 'thread list'
2026-12-21T22:50:01.425+09:00    done=True after 1.275s
2026-12-21T22:50:04.391+09:00  SEND 'bt'
2026-12-21T22:50:05.667+09:00    done=True after 1.276s
2026-12-21T22:50:08.380+09:00  SEND 'thread select 78'
2026-12-21T22:50:09.656+09:00    done=True after 1.276s
2026-12-21T22:50:12.468+09:00  SEND 'frame variable i q'
2026-12-21T22:50:13.744+09:00    done=True after 1.276s
2026-12-21T22:50:16.797+09:00  SEND 'register read PC errorPC'
2026-12-21T22:50:18.073+09:00    done=True after 1.276s
2026-12-21T22:50:20.895+09:00  SEND 'disassemble -p -c 6'
2026-12-21T22:50:22.426+09:00    done=True after 1.531s
2026-12-21T22:50:25.659+09:00  CAPTURE tmux capture-pane -e -p -t s -S - -E - > 01-core-cli.ansi ; same without -e > 01-core-cli.txt
