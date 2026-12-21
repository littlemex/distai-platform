#!/bin/bash
# usage: attach.sh <prog> <label> [eager]
cd /root/t
prog=$1; label=$2
if [ "$3" = eager ]; then export CUDA_MODULE_LOADING=EAGER CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1; fi
CUDA_VISIBLE_DEVICES=${DEV:-0} ./$prog ${ARGS} > out/$label.prog.log 2>&1 &
PID=$!; export PID
unset CUDA_MODULE_LOADING CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION
sleep ${PRE:-5}
./run.sh ${SCRIPT:-03a_attach.lldbx} $label.txt
sleep ${POST:-5}
kill $PID 2>/dev/null; sleep 1; kill -9 $PID 2>/dev/null
echo "prog log tail:"; tail -4 out/$label.prog.log
