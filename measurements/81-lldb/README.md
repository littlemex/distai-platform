# Measurements behind issue #81 (LLDB with the NVIDIA GPU plugin)

This branch is not merged. It holds the programs, scripts, manifests, changes to the miles example, commands and small result files behind the tables of [`docs/design-notes/lldb-gpu-debugging.md`](https://github.com/littlemex/distai-platform/blob/main/docs/design-notes/lldb-gpu-debugging.md) and the example [`examples/tools/gpu-debug/`](https://github.com/littlemex/distai-platform/tree/main/examples/tools/gpu-debug). Values of the cell that was used are replaced: `ACCOUNT_ID`, `${REGISTRY}` (the ECR registry host), `CELL` (the cell name), `node-a` / `node-b` / `node-x` (node names), `POD_A_IP` / `POD_B_IP` / `PRIVATE_IP`, `GPU-UUID-N`, and local paths (`${MILES_DIR}`, `${OUT_DIR}`). Full job logs and the LLDB build tarball are not included; the result files here are the extracts the note quotes.

## Environment

| Item | Value |
| --- | --- |
| Nodes | 2 x `g7.48xlarge` (8 x RTX PRO 4500 Blackwell, sm_120, 2 EFA interfaces each) for the small programs and the RL runs; `g7.2xlarge` and a CPU node for the example's image |
| Driver | 595.91.07 |
| Cluster | Amazon EKS 1.37, Amazon Linux 2023 nodes, Karpenter, NVIDIA device plugin; no KubeRay and no FSx for Lustre |
| LLDB | `clayborg/llvm-project` commit `ebc66f262920ab78385b12fb42be1c9e37a57dfb`. For the small programs and the RL runs it was built in the Pod of [`small-programs/k8s/01-build-pod.yaml`](small-programs/k8s/01-build-pod.yaml) with the commands below; the example's `Dockerfile` builds the same commit |

LLDB build used for the small programs and the RL runs (inside that Pod, CUDA 13.0 toolkit image):

```bash
git init && git remote add origin https://github.com/clayborg/llvm-project.git
git fetch --depth 1 origin ebc66f262920ab78385b12fb42be1c9e37a57dfb && git checkout FETCH_HEAD
cmake -G Ninja llvm -DCMAKE_BUILD_TYPE=Release -DLLVM_ENABLE_PROJECTS="clang;lldb" -DLLVM_TARGETS_TO_BUILD="X86;NVPTX" -DLLDB_ENABLE_NVGPU_PLUGIN=ON -DLLDB_ENABLE_PYTHON=ON -DPython3_EXECUTABLE=/usr/bin/python3 -DLLDB_ENABLE_LIBEDIT=ON -DLLDB_ENABLE_CURSES=ON -DLLDB_ENABLE_LZMA=ON -DLLDB_INCLUDE_TESTS=ON -DNVGPU_NVCC_PATH=/usr/local/cuda/bin/nvcc -DNVGPU_DISASSEMBLER_PATH=/usr/local/cuda/bin/nvdisasm -DCMAKE_INSTALL_PREFIX=/opt/lldb-nvgpu
ninja lldb lldb-server liblldb lldb-python-scripts lldb-argdumper
ninja install-lldb install-lldb-server install-liblldb install-lldb-python-scripts install-lldb-argdumper
```

Raw output: [`small-programs/raw/01-build.log`](small-programs/raw/01-build.log), [`small-programs/raw/01-cmake.log`](small-programs/raw/01-cmake.log).

## Small programs (note: "What the debugger sees on sm_120", "Constraints", "EAGER processes after an attach", "Permissions")

The programs are in [`small-programs/src/`](small-programs/src), built with [`small-programs/src/build.sh`](small-programs/src/build.sh) (`_G` = `-G`, `_L` = `-lineinfo`). [`small-programs/src/drive.py`](small-programs/src/drive.py) runs an LLDB command file from [`small-programs/src/scripts/`](small-programs/src/scripts) through the SB API and timestamps every event; [`small-programs/src/run.sh`](small-programs/src/run.sh) wraps it. Commands ran in `/root/t` of the build Pod with `PATH=/opt/lldb-nvgpu/bin:$PATH`.

| Note row | Commands | Output |
| --- | --- | --- |
| Fork's own tests | `ninja lldb-test-depends`, then `./bin/llvm-lit -sv --param nvgpu-jobs=2` on the 12 directories under `lldb/test/API/gpu/nvidia` (`attach registers memory threads exception corefiles disass stepping assert detach_keep_stopped interrupt lineinfo`) | [`01b_lit_smoke.log`](small-programs/raw/01b_lit_smoke.log) |
| GPU target, threads, backtrace, registers, breakpoints, stop time (125,952 threads) | `./run.sh 02a_vadd.lldbx 02a_vadd_G.txt ./vadd_G 1`, the same with `./vadd_L` | [`02a_vadd_G.txt`](small-programs/raw/02a_vadd_G.txt), [`02a_vadd_L.txt`](small-programs/raw/02a_vadd_L.txt) |
| Shared memory, 16,384 threads | `./run.sh 02c_smem.lldbx 02c_smem_G.txt ./smem_G` | [`02c_smem_G.txt`](small-programs/raw/02c_smem_G.txt) |
| Device `assert`, backtrace into `__assert_fail` | `./run.sh 02d_assert.lldbx 02d_assert_G.txt ./assert_G` | [`02d_assert_G.txt`](small-programs/raw/02d_assert_G.txt) |
| Illegal address, `errorPC` | `./run.sh 02e_illegal.lldbx 02e_illegal_G.txt ./illegal_G` | [`02e_illegal_G.txt`](small-programs/raw/02e_illegal_G.txt) |
| GPU core files, write time | `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1 CUDA_COREDUMP_FILE=/root/t/cores/illegal_G.nvcudmp ./illegal_G` (also `illegal_L`, `assert_G`), then `./run.sh 02f_core.lldbx 02f_core_illegal_G.txt "--core /root/t/cores/illegal_G.nvcudmp"` | [`02f_core_*.txt`](small-programs/raw), [`02f_core_timing.txt`](small-programs/raw/02f_core_timing.txt) |
| Late attach to an `EAGER` and a lazy process, interrupt 0.135 s | `./attach.sh spin_L 03a_attach_spin_L_eager eager`, `./attach.sh spin_L 03a_attach_spin_L_lazy` ([`attach.sh`](small-programs/src/attach.sh), [`03a_attach.lldbx`](small-programs/src/scripts/03a_attach.lldbx)) | [`03a_attach_spin_L_*.txt`](small-programs/raw) |
| Attach time, slowdown, short kernels that do not resume | `./slow.sh 03b_slow_r1 30` (and `r2`, `r3`; 5.2 ms), `KIT=10000 ./slow.sh 03b_slow_mid_r1 30` (0.53 ms), `KIT=100 ./slow.sh 03b_slow_short_r1 30` (and `r2`; 0.02 ms); `python3 analyze_slow.py 03b_slow_r1.prog.log 03b_slow_r1.lldb.log` ([`slow.sh`](small-programs/src/slow.sh), [`bench.cu`](small-programs/src/bench.cu), [`attach_timing.py`](small-programs/src/attach_timing.py), [`analyze_slow.py`](small-programs/src/analyze_slow.py)) | [`03b_slow_*`](small-programs/raw), [`03b_slow_short_r2.hung-stacks.txt`](small-programs/raw/03b_slow_short_r2.hung-stacks.txt) |
| Another process on another GPU | `AVIS=0 ./cross.sh 03c_cross_vis0`, `AVIS=0,1 ./cross.sh 03c_cross_vis01`, `python3 analyze_cross.py 03c_cross_vis0.B.log 03c_cross_vis0.A.txt` ([`cross.sh`](small-programs/src/cross.sh), [`03c_hold.lldbx`](small-programs/src/scripts/03c_hold.lldbx)) | [`03c_cross_*`](small-programs/raw) |
| Another GPU of the same process | `./multigpu_L` without LLDB, then `./run.sh 03d_multigpu.lldbx 03d_multigpu_L.txt ./multigpu_L` | [`03d_multigpu_L.txt`](small-programs/raw/03d_multigpu_L.txt) |
| `cuda-gdb` on the 0.02 ms program | `CUDA_MODULE_LOADING=EAGER CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1 CUDA_VISIBLE_DEVICES=0 ./bench_L 0 120 A 100 &`, then `cuda-gdb -q -batch -p $P -ex "info cuda kernels" -ex "info cuda devices" -ex detach` | [`03e_cudagdb_*`](small-programs/raw) |
| Triton 3.6 | `CUDA_VISIBLE_DEVICES=0 ./run.sh 04a_triton.lldbx 04a_triton_lineinfo.txt python3 /root/t/tri_add.py 3`, and the same with `TRITON_CACHE_DIR=/tmp/tc_noline TRITON_DISABLE_LINE_INFO=1` ([`tri_add.py`](small-programs/src/tri_add.py)) | [`04a_triton_*.txt`](small-programs/raw) |
| TLX warp specialization | `pip install triton-utlx` in a venv, the tutorials' `pytest`, then `./run.sh 04e_tlx_ws.lldbx 04e_tlx_ws.txt python tlx_ws.py` ([`tlx_ws.py`](small-programs/src/tlx_ws.py)) | [`04b_*`, `04c_*`, `04d_*`, `04e_tlx_ws.txt`](small-programs/raw) |
| Python frames, thread names, the PyTorch loop | `python3 torch_loop.py &`, `py-spy dump --native --pid $P`, `py-spy dump --pid $P`, `PID=$P ./run.sh 05a_torch_cpu.lldbx 05a_torch_cpu_lazy.txt`; GPU attach: `CUDA_MODULE_LOADING=EAGER CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1 python3 torch_loop.py &`, `python3 attach_timing.py $P 20` ([`torch_loop.py`](small-programs/src/torch_loop.py)) | [`05a_*`, `05b_*`](small-programs/raw) |
| Permissions: capabilities, other UID, `restricted`, GPU devices, `kubectl debug`, Pod Security | `kubectl apply -f` the four [`06-perm-*.yaml`](small-programs/k8s), `kubectl exec a1-perm-$v -- lldb -b -o "process attach -p $T" -o "thread list" -o detach`; `kubectl debug a1-build --target=main --container=dbg-general --profile=general --custom=06-debug-custom.json --image=MILES_IMAGE -- sleep 3600` (and `--profile=baseline`); `kubectl apply -f 06-psa-variants.yaml`; `kubectl label --dry-run=server --overwrite ns lldb-exp pod-security.kubernetes.io/enforce=baseline` (and `restricted`) | [`06*.txt`](small-programs/raw) |

## RL runs (note: "The RL runs", "EAGER processes after an attach", "Socket and EFA as seen from the debugger", "Cost of looking at a running job")

### Setup

- Image: the miles example's `miles.Dockerfile` of `awslabs/awsome-distributed-ai` at `f29a252a946b35f0f51343d22a18b753ad58e25d`, unchanged, built with that example's `kubernetes/buildkit-job.yaml` plus a node selector and a GPU toleration ([`rl/manifests/buildkit-job.diff`](rl/manifests/buildkit-job.diff)); model and data placed on each node's `/fsx` hostPath with its `data-prep-pod.yaml` ([`rl/manifests/data-prep-pod.diff`](rl/manifests/data-prep-pod.diff)).
- Ray without KubeRay: [`rl/manifests/ray-head.yaml`](rl/manifests/ray-head.yaml) on the CPU NodePool, workers from [`rl/manifests/ray-worker.tmpl.yaml`](rl/manifests/ray-worker.tmpl.yaml) with [`rl/manifests/mkworker.sh`](rl/manifests/mkworker.sh) (`mkworker.sh a2-ray-w-a NODE 6 80 400Gi node_a`), labelled so that the example's `run-on-cluster.sh` finds them. `RAY_DEFAULT_PYTHON_VERSION_MATCH_LEVEL=minor` on both, because the head image has Python 3.12.12 and the miles image 3.12.3.
- miles: one environment file per run in [`rl/miles/`](rl/miles), and [`rl/miles/run_grpo_qwen3_4b.sh.diff`](rl/miles/run_grpo_qwen3_4b.sh.diff), which adds `RUN_NO_RECOMPUTE`, `RUN_NCCL_DEBUG` and `RUN_EXTRA_ENV` (for example `NCCL_NET=Socket`) to `recipe/run_grpo_qwen3_4b.sh`. The sm_120 settings (`--attention-backend unfused`, dropouts 0, fp32 softmax and gradient accumulation) are in the environment files.
- `EAGER` runs: SGLang sets `CUDA_MODULE_LOADING=AUTO` for its schedulers, so [`rl/manifests/dp81-site/sitecustomize.py`](rl/manifests/dp81-site/sitecustomize.py), first on `PYTHONPATH`, sets it back to `EAGER` when `DP81_FORCE_EAGER=1`.
- Tools copied into the Pods' `/tmp`: [`rl/scripts/podsnap.py`](rl/scripts/podsnap.py) (attach with LLDB's SB API, record threads, stacks, modules and timestamps, detach; `--no-gpu` for CPU only, `resample`, `sample`, `pysample`, `--hold`), [`waitphase.sh`](rl/scripts/waitphase.sh) (waits for the generation or training phase by GPU utilization), [`waitlog.sh`](rl/scripts/waitlog.sh), [`netmon.py`](rl/scripts/netmon.py) (waits for a receive rate on `eth0`), [`gpumon.sh`](rl/scripts/gpumon.sh). [`rl/scripts/launch.sh`](rl/scripts/launch.sh) waits until no GPU process is left and submits a run; [`rl/scripts/parse_run.py`](rl/scripts/parse_run.py) turns a job log into the per-rollout table.

### Runs

| Run | Command (from `${MILES_DIR}`) | Timings |
| --- | --- | --- |
| R1 | `./run-on-cluster.sh --env ./env_vars.r1` | [`rl/runs/r1-main.timings.txt`](rl/runs/r1-main.timings.txt) |
| R2 socket, R2 EFA | `launch.sh ./env_vars.r2-socket ...`, `launch.sh ./env_vars.r2-efa ...` | [`r2-socket.timings.txt`](rl/runs/r2-socket.timings.txt), [`r2-efa.timings.txt`](rl/runs/r2-efa.timings.txt), NCCL excerpts `*.nccl-excerpt.txt` |
| Broadcast | `kubectl exec a2-ray-w-b -- env NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,NET NCCL_NET=Socket python3 /tmp/bcast_bench.py --rank-base 0 --nlocal 1 --world 7 --master POD_B_IP` and on `a2-ray-w-a` with `--rank-base 1 --nlocal 6`; EFA without `NCCL_NET=Socket` ([`bcast_bench.py`](rl/scripts/bcast_bench.py)) | [`bcast-summary.txt`](rl/runs/bcast-summary.txt), [`bcast-efa-src.log`](rl/runs/bcast-efa-src.log), [`bcast-socket-src.log`](rl/runs/bcast-socket-src.log) |
| `EAGER`, socket, CPU-only attach | `launch.sh ./env_vars.r2-socket-lldb ...`, then [`r2_lldb_protocol.sh socket`](rl/scripts/r2_lldb_protocol.sh) (`podsnap.py lldb --no-gpu --pid TRAINER_RANK0` and `--pid SCHEDULER` during generation) | [`r2-socket-lldb.timings.txt`](rl/runs/r2-socket-lldb.timings.txt), [`rl/lldb/r2-socket-protocol.console.txt`](rl/lldb/r2-socket-protocol.console.txt), [`rl/lldb/snap-socket-eager/`](rl/lldb/snap-socket-eager) |
| `EAGER`, EFA, GPU and CPU-only attach | `launch.sh ./env_vars.r2-efa-eagergpu ...`; during generation `podsnap.py lldb --pid SCHEDULER_1` (GPU), `podsnap.py lldb --no-gpu --pid TRAINER_RANK0`, `podsnap.py lldb --no-gpu --pid SCHEDULER_0`; then `podsnap.py lldb --pid TRAINER_RANK1` | [`r2-efa-eagergpu.timings.txt`](rl/runs/r2-efa-eagergpu.timings.txt), [`rl/lldb/snap-efa-eager/`](rl/lldb/snap-efa-eager) |
| Lazy, socket, cost of looking | `launch.sh ./env_vars.r2-socket-lazylldb ...`; L1 to L9 below | [`r2-socket-lazylldb.timings-with-ts.txt`](rl/runs/r2-socket-lazylldb.timings-with-ts.txt), [`rl/lldb/snap-socket-lazy/`](rl/lldb/snap-socket-lazy) |
| Lazy, EFA, module and thread lists | `launch.sh ./env_vars.r2-efa-lazylldb ...`; `podsnap.py lldb --no-gpu` on trainer rank 0 and a scheduler during generation | [`r2-efa-lazylldb.timings.txt`](rl/runs/r2-efa-lazylldb.timings.txt), [`rl/lldb/snap-efa-lazy/`](rl/lldb/snap-efa-lazy) |
| Broadcast with LLDB | `bcast_bench.py ... --iters 60` (socket) and `--port 29612 --iters 300` (EFA), `podsnap.py lldb --no-gpu --pid WORKER` on the sender and on one receiver during a transfer | [`bcast-*-long-*.log`](rl/runs), [`rl/lldb/snap-bcast/`](rl/lldb/snap-bcast) |
| R1 with LLDB (`EAGER` trainer) | `./run-on-cluster.sh --env ./env_vars.r1-lldb`; `podsnap.py lldb --pid SCHEDULER` (E1), `podsnap.py lldb --pid TRAINER_RANK0` (E2, GPU), `podsnap.py lldb --no-gpu --pid TRAINER_RANK0` (E2b), `podsnap.py sample --pid TRAINER_RANK0 --n 20 --interval 1` (E3), `podsnap.py pyspy --role trainer --role rollout` (E4) | [`r1-lldb2.timings.txt`](rl/runs/r1-lldb2.timings.txt), [`rl/lldb/e*.console.txt`](rl/lldb), [`rl/lldb/snap/`](rl/lldb/snap) |

The cost-of-looking rows of the note (run `r2-socket-lazylldb`), all in the Pods with `podsnap.py`:

| Row | Command |
| --- | --- |
| One attach to the scheduler during generation (L1) | `waitphase.sh gen 120; podsnap.py lldb --no-gpu --pid SCHEDULER` |
| One attach to trainer rank 0 during training (L2) | `waitphase.sh train 120; podsnap.py lldb --no-gpu --pid TRAINER_RANK0` |
| During the weight sync (L3) | `waitlog.sh TRAINER_RANK0 "Timer update_weights_implementation start" 120; podsnap.py lldb --no-gpu ...`, and `netmon.py --until-rate 200 --dir rx --seconds 120; podsnap.py lldb --no-gpu --pid SCHEDULER` |
| Once per second, 20 times (L4, L5) | `podsnap.py resample --pid PID --n 20 --interval 1` |
| `py-spy`, 20 times (L6, L7) | `podsnap.py pysample --pid PID --n 20 --interval 1` |
| Scheduler held 60 s (L8) | `waitlog.sh TRAINER_RANK0 "Timer actor_train start" 120; gpumon.sh 120` on the trainer Pod, `podsnap.py lldb --no-gpu --hold 60 --pid SCHEDULER` |
| `ray stack` (L9) | `ray stack` in the trainer Pod, with a `sudo` that only runs its arguments |

## The example's image (note: "Measurements with the example's image")

The example's own steps produce most of these rows; their output is in the pull request's test results. The rest:

| Note row | Commands | Output |
| --- | --- | --- |
| Build: ephemeral storage and memory | [`mon.sh`](example-image/mon.sh) polls `kubectl get --raw /api/v1/nodes/NODE/proxy/stats/summary` every 30 s for the build Pod, during the build of step 2 | [`build-usage-1.log`](example-image/build-usage-1.log) (a build with `push=false`, before the request was lowered to 20Gi), [`build-usage-2.log`](example-image/build-usage-2.log) (step 2 of the verification run) |
| Build on the CPU NodePool | The Job of step 2, rendered with `BUILD_NODEPOOL=optional-pool` (the cell's CPU NodePool) and `push=false`, then `kubectl get events --field-selector reason=FailedScheduling` | [`cpu-pool-check.txt`](example-image/cpu-pool-check.txt) |
| Pod Security `restricted`, first try | The three Pods with a `restricted` security context added by [`restricted/sc.py`](example-image/restricted/sc.py) ([`restricted/*.yaml`](example-image/restricted)), in a namespace labelled `pod-security.kubernetes.io/enforce=restricted`; core file, `lldb` launch with and without `settings set target.disable-aslr false`, `kubectl debug --profile=restricted` and attach | [`restricted/gpu-nonroot.log`](example-image/restricted/gpu-nonroot.log), [`restricted/restricted-attach.log`](example-image/restricted/restricted-attach.log) |
| The interactive session, exit codes with and without the core dump variables, `%h.%p`, `kernel.core_pattern` and `ulimit -c 0`, `run` without `settings set target.disable-aslr false`, GPU devices in the Pod's container and in an ephemeral container, the attach without `search-paths`, the stop time of `gpu-heartbeat` (5 attaches), re-running the ConfigMap and Secret commands of step 2 | [`extras.zsh`](example-image/extras.zsh) (with [`interactive.exp`](example-image/interactive.exp), which types the session's commands into `kubectl exec -it`), from a clone of the example's branch after the step 1 block, with the manifests as they are, in a namespace enforcing `restricted` | [`extras.log`](example-image/extras.log) |
| Pod Security `restricted` with the reader Pod: the core file written in the GPU Pod and read with `target create --core` there and in the reader Pod on a node with no GPU; the interactive session, the exit codes, `kubectl debug --profile=restricted` with a per-run container name, and 5 more timed attaches | [`extras-restricted-reader.zsh`](example-image/extras-restricted-reader.zsh) (with [`interactive.exp`](example-image/interactive.exp)), run in the same way as `extras.zsh`, in a namespace enforcing `restricted`, with all three Pods in it at once | [`extras-restricted-reader.log`](example-image/extras-restricted-reader.log) |
| `kubectl cp` of the core file out of the GPU Pod: resets and short copies | [`cp-reset.zsh`](example-image/cp-reset.zsh) (run with `KUBECTL_DIR`, `KUBECONFIG`, `REPO_CLONE` and `ECR_REPOSITORY` set): 10 copies in a row from the machine that runs `kubectl`, the exit status and size of each, then LLDB on a short copy | [`cp-reset.log`](example-image/cp-reset.log) |
