#!/usr/bin/env bash
# waitphase.sh gen|train [timeout_s] -- block until the job is in that phase, judged from GPU
# utilisation: gen = a rollout GPU busy while trainer GPUs idle; train = trainer GPU busy.
# TRAIN_GPUS / ROLL_GPUS override the default (0,1 / 2,3,4,5) GPU index lists.
ph=$1; to=${2:-300}; T=${TRAIN_GPUS:-0,1}; R=${ROLL_GPUS:-2,3,4,5}
end=$((SECONDS+to))
while [ $SECONDS -lt $end ]; do
  mapfile -t u < <(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits)
  tmax=0; for i in ${T//,/ }; do [ "${u[$i]}" -gt $tmax ] && tmax=${u[$i]}; done
  rmax=0; for i in ${R//,/ }; do [ "${u[$i]}" -gt $rmax ] && rmax=${u[$i]}; done
  if [ "$ph" = gen ] && [ $rmax -gt 50 ] && [ $tmax -lt 10 ]; then echo "phase=gen train_max=$tmax roll_max=$rmax at $(date -u +%T.%N)"; exit 0; fi
  if [ "$ph" = train ] && [ $tmax -gt 50 ]; then echo "phase=train train_max=$tmax roll_max=$rmax at $(date -u +%T.%N)"; exit 0; fi
  sleep 0.1
done
echo "timeout waiting for $ph"; exit 1
