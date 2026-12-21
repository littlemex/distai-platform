#!/usr/bin/env bash
# usage: mkworker.sh <name> <node-hostname> <gpus> <cpu> <mem> <tag>
set -euo pipefail
d="$(cd "$(dirname "$0")" && pwd)"
sed -e "s#__NAME__#$1#" -e "s#__NODESEL__#kubernetes.io/hostname: $2#" -e "s#__GPUS__#$3#g" \
    -e "s#__CPU__#$4#g" -e "s#__MEM__#$5#g" -e "s#__TAG__#$6#g" "$d/ray-worker.tmpl.yaml"
