#!/usr/bin/env bash
# gpumon.sh <seconds> -- print UTC time and every GPU's utilisation once per second
for i in $(seq "$1"); do echo "$(date -u +%T) $(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits | tr '\n' ' ')"; sleep 1; done
