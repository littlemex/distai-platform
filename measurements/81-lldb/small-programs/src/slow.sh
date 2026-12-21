#!/bin/bash
# usage: slow.sh label holdsec [stopsec]
cd /root/t; export PATH=/var/lib/dp81/lldb-nvgpu/bin:$PATH; export PYTHONPATH=$(lldb -P)
lab=$1
CUDA_MODULE_LOADING=EAGER CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1 CUDA_VISIBLE_DEVICES=${DEV:-0} ./${PROG:-bench_L} 0 $((15+$2+${3:-0}+25)) A ${KIT:-100000} > out/$lab.prog.log 2>&1 &
P=$!; sleep 15
python3 /root/t/attach_timing.py $P $2 $3 > out/$lab.lldb.log 2>&1
wait $P
cat out/$lab.lldb.log
