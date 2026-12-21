#!/bin/bash
# usage: run.sh script out exe args...
export PATH=/var/lib/dp81/lldb-nvgpu/bin:$PATH
export PYTHONPATH=$(lldb -P)
cd /root/t
s=$1; o=$2; shift 2
timeout ${TMO:-600} python3 /var/lib/dp81/lldb-nvgpu/drive.py scripts/$s "$@" > out/$o 2>&1
echo "exit=$? lines=$(wc -l < out/$o)"
