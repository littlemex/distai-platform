#!/bin/bash
export KUBECONFIG=${KUBECONFIG} AWS_PROFILE=default
K=~/tmp/lldb/kubectl/kubectl; N=gpu-debug-m6
while true; do
  P=$($K -n $N get pod -l job-name=gpu-debug-build -o jsonpath='{.items[0].metadata.name} {.items[0].spec.nodeName} {.items[0].status.phase}')
  set -- $P
  [ "$3" = "Succeeded" -o "$3" = "Failed" ] && { echo "$(date -u +%T) phase=$3"; break; }
  if [ -n "$2" ]; then
    $K get --raw /api/v1/nodes/$2/proxy/stats/summary 2>/dev/null | python3 -c '
import json,sys,time
d=json.load(sys.stdin)
for p in d["pods"]:
  if p["podRef"]["name"]==sys.argv[1]:
    e=p.get("ephemeral-storage",{}); m=[c.get("memory",{}).get("workingSetBytes",0) for c in p.get("containers",[])]
    print(time.strftime("%H:%M:%S",time.gmtime()), "eph_used_GiB=%.2f"%(e.get("usedBytes",0)/2**30), "mem_ws_GiB=%.2f"%(sum(m)/2**30), flush=True)
' "$1"
  fi
  sleep 30
done
