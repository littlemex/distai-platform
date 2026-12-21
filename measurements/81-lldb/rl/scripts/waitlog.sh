#!/usr/bin/env bash
# waitlog.sh <pid> <regex> [timeout_s] -- block until the Ray worker log of <pid> (this Pod's
# /tmp/ray/session_latest/logs/worker-*-<pid>.{out,err}) prints a new line matching <regex>.
pid=$1; rx=$2; to=${3:-300}
f=$(ls /tmp/ray/session_latest/logs/worker-*-"$pid".err 2>/dev/null | head -1)
[ -n "$f" ] || f=$(ls /tmp/ray/session_latest/logs/worker-*-"$pid".out | head -1)
timeout "$to" tail -n0 -F "$f" 2>/dev/null | grep -m1 -E "$rx" >/dev/null && echo "matched '$rx' in $(basename $f) at $(date -u +%T.%N)"
