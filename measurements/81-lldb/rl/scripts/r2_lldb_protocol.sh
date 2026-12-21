#!/usr/bin/env bash
# r2_lldb_protocol.sh <tag> -- CPU-side LLDB / py-spy observation protocol for an R2 run that is
# already running (trainer Pod a2-ray-w-b, rollout Pod a2-ray-w-a). Runs from the Mac with kubectl
# only; every observation runs inside the Pods with scripts/podsnap.py. Output: /tmp/snap/<tag>/...
# in each Pod, then copied to lldb/snap-<tag>/ here, plus a console log on stdout.
set -u
TAG=$1
export KUBECONFIG=${KUBECONFIG}
K="kubectl -n lldb-exp exec"
A=a2-ray-w-a; B=a2-ray-w-b
LL='export PATH=/opt/lldb-nvgpu/bin:/tmp/lldb-nvgpu/bin:$PATH;'
mark() { echo "=== $(date -u +%T.%N | cut -c1-12) $*"; }

trainer0=$($K $B -- python3 /tmp/podsnap.py list | awk '/^trainer/ && /gpu0:/ {sub("pid=","",$2); print $2; exit}')
sched0=$($K $A -- python3 /tmp/podsnap.py list | awk '/^rollout/ && /gpu0:/ {sub("pid=","",$2); print $2; exit}')
mark "trainer rank0 pid=$trainer0 (B), scheduler on gpu0 pid=$sched0 (A)"
$K $B -- python3 /tmp/podsnap.py list; $K $A -- python3 /tmp/podsnap.py list

# netmon on the rollout Pod for the whole protocol: eth0 bursts = socket weight sync bytes
$K $A -- bash -c "pkill -f netmon.py; nohup python3 /tmp/netmon.py > /tmp/snap-netmon-$TAG.txt 2>&1 &"

snap_both() {  # $1 = label; CPU-only snapshot of trainer rank0 and scheduler0 at the same time
  $K $B -- bash -c "$LL python3 /tmp/podsnap.py lldb --no-gpu --pid $trainer0 --out /tmp/snap/$TAG/$1-trainer" &
  $K $A -- bash -c "$LL python3 /tmp/podsnap.py lldb --no-gpu --pid $sched0 --out /tmp/snap/$TAG/$1-rollout" &
  wait
}

mark "S1 generation"; $K $A -- env TRAIN_GPUS=' ' ROLL_GPUS=0,1,2,3,4,5 bash -c '/tmp/waitphase.sh gen 300' ; snap_both s1-gen
sleep 40
mark "S2 training"; $K $B -- env TRAIN_GPUS=0,1,2,3 ROLL_GPUS=' ' bash -c '/tmp/waitphase.sh train 300'; sleep 2; snap_both s2-train
sleep 20
mark "S3 weight sync"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer update_weights_implementation start' 300; $LL python3 /tmp/podsnap.py lldb --no-gpu --pid $trainer0 --out /tmp/snap/$TAG/s3-sync-trainer" &
$K $A -- bash -c "python3 /tmp/netmon.py --until-rate 200 --dir rx --seconds 120; $LL python3 /tmp/podsnap.py lldb --no-gpu --pid $sched0 --out /tmp/snap/$TAG/s3-sync-rollout" &
wait
sleep 60
mark "S4 lldb resample x20 trainer rank0 (attach/bt/detach, no continue)"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer update_weights end' 300; $LL python3 /tmp/podsnap.py resample --pid $trainer0 --n 20 --interval 1 --out /tmp/snap/$TAG/s4-resample-trainer"
sleep 60
mark "S5 py-spy x20 trainer rank0"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer update_weights end' 300; python3 /tmp/podsnap.py pysample --pid $trainer0 --n 20 --interval 1 --out /tmp/snap/$TAG/s5-pysample-trainer"
sleep 60
mark "S6 lldb sample x20 scheduler0 (CPU only)"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer update_weights end' 300"
$K $A -- bash -c "$LL python3 /tmp/podsnap.py resample --pid $sched0 --n 20 --interval 1 --out /tmp/snap/$TAG/s6-resample-rollout"
sleep 60
mark "S7 py-spy x20 scheduler0"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer update_weights end' 300"
$K $A -- bash -c "python3 /tmp/podsnap.py pysample --pid $sched0 --n 20 --interval 1 --out /tmp/snap/$TAG/s7-pysample-rollout"
sleep 60
mark "S8 hold scheduler0 stopped 90s from trainer train start (does the trainer stall?)"
$K $B -- bash -c "/tmp/waitlog.sh $trainer0 'Timer actor_train start' 300"
$K $B -- bash -c "mkdir -p /tmp/snap/$TAG/s8-hold; nohup /tmp/gpumon.sh 150 > /tmp/snap/$TAG/s8-hold/trainer-gpu-util.txt 2>&1 &"
$K $A -- bash -c "$LL python3 /tmp/podsnap.py lldb --no-gpu --hold 90 --pid $sched0 --out /tmp/snap/$TAG/s8-hold-rollout"
mark "S8 detached"
sleep 120
mark "done"
$K $A -- bash -c "pkill -f netmon.py; cp /tmp/snap-netmon-$TAG.txt /tmp/snap/$TAG/netmon-rollout-pod.txt"
mkdir -p ${OUT_DIR}/lldb/snap-$TAG
for p in $A $B; do $K $p -- tar cf - -C /tmp/snap $TAG | tar xf - -C ${OUT_DIR}/lldb/snap-$TAG --strip-components=1; done
