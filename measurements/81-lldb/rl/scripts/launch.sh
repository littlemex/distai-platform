#!/usr/bin/env bash
# launch.sh <env-file> <log> -- wait until no GPU process is left in either worker Pod (a finished
# job's actors can linger for minutes and hold GPU memory), then run the awsome launcher.
set -u
export KUBECONFIG=${KUBECONFIG}
for i in $(seq 1 60); do
  n=0; for p in a2-ray-w-a a2-ray-w-b; do
    c=$(kubectl -n lldb-exp exec $p -- nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | wc -l); n=$((n+c)); done
  [ $n -eq 0 ] && break; echo "waiting: $n GPU processes left"; sleep 10
done
cd ${MILES_DIR} && ./run-on-cluster.sh --env "$1" > "$2" 2>&1
