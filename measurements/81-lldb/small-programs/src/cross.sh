#!/bin/bash
# usage: cross.sh label  (env AVIS = CUDA_VISIBLE_DEVICES for A)
cd /root/t
CUDA_VISIBLE_DEVICES=1 ./bench_L 0 70 B > out/$1.B.log 2>&1 &
BP=$!; sleep 15
CUDA_VISIBLE_DEVICES=${AVIS:-0} ./run.sh 03c_hold.lldbx $1.A.txt ./bench_L 0 60 A
wait $BP
grep MARK out/$1.A.txt
