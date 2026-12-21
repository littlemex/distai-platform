# gpu-debug (issue #81)

An image with LLDB and its NVIDIA GPU plugin, and the manifests to use it on this platform: produce a GPU core file in a crashing GPU Pod, read it there or on a node with no GPU, debug a small kernel, and look at the CPU side of a running GPU process with `kubectl debug`.

**The NVIDIA backend of LLDB is not in an LLVM release.** LLVM 23.1 has the accelerator plugin interface, but the NVIDIA (`NVGPU`) backend exists only on a fork, [`clayborg/llvm-project`](https://github.com/clayborg/llvm-project), branch `meta-nvidia`, which changes daily. This example builds that fork at one pinned commit, [`ebc66f262920ab78385b12fb42be1c9e37a57dfb`](https://github.com/clayborg/llvm-project/tree/ebc66f262920ab78385b12fb42be1c9e37a57dfb). When the backend lands upstream, this example is re-pinned to the LLVM release (see [Re-pinning](#re-pinning)).

**This is an example, not part of the platform.** It lives under `examples/`, not `gitops/` (see [`../../../AGENTS.md`](../../../AGENTS.md) section 3): nothing in `infra/foundation/` or `gitops/` depends on it, and nothing here is delivered to a cell.

The measurements behind every statement about what works and what does not are in [`docs/design-notes/lldb-gpu-debugging.md`](../../../docs/design-notes/lldb-gpu-debugging.md).

## What it is for, and what it is not for

| Use it for | How |
| --- | --- |
| Post-mortem analysis of a GPU crash | Set `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1` and `CUDA_COREDUMP_FILE` on the workload; the driver writes a GPU core file when a kernel raises an exception (illegal address, device `assert`). LLDB shows the faulting warp, the source line of the error PC, registers, global memory, SASS, and variables of a `-G` build. The core file can be read on a node with no GPU |
| Debugging a small kernel that reproduces a problem, including a Triton kernel | Run the program under LLDB in a GPU Pod: breakpoints by kernel name or source line (`.cu`, or `.py` for Triton), warps and lanes, registers, memory, instruction step |
| The CPU side of a process that seems stuck | `kubectl debug` attaches an ephemeral container with LLDB to the Pod, takes the native stacks of every thread and detaches; the process continues |

**Do not use it on the GPU side of a live training or inference process.** LLDB sees the GPU of a running process only when that process was started with `CUDA_MODULE_LOADING=EAGER`, and with the backend at this commit an `EAGER` process that LLDB attached to, even only on the CPU side, blocks in its next CUDA call after the detach and does not recover ([#49](https://github.com/littlemex/distai-platform/issues/49), and [Known issues](#known-issues)). For the Python stacks of a running job use `py-spy dump --nonblocking`; for a collective that hangs, PyTorch's Flight Recorder; for live GPU debugging on NVIDIA, `cuda-gdb`.

## What is in this directory

| Path | What it is |
| --- | --- |
| `Dockerfile` | Two stages. `build`: the CUDA development image (digest-pinned) compiles LLDB (Release, Python scripting, `LLDB_ENABLE_NVGPU_PLUGIN=ON`) and the two sample programs. `runtime`: Ubuntu 24.04 (digest-pinned) with only the libraries LLDB needs and `nvdisasm`; the build fails if `lldb` or `import lldb` cannot start there |
| `src/illegal-address.cu` | One thread of a kernel stores through address `0x10` (`Warp MMU Fault`). Built as `illegal-address-debug` (`-G`, with variables) and `illegal-address` (`-lineinfo`) |
| `src/gpu-heartbeat.cu` | Launches a kernel in a loop and prints its launch rate once per second; stands in for a running GPU workload |
| `manifests/00-namespace.yaml` | The namespace; Pod Security `warn` and `audit` at `baseline` |
| `manifests/build-job.yaml` | Rootless BuildKit Job that builds the `Dockerfile` in the cluster and pushes it to Amazon ECR |
| `manifests/core-gpu-pod.yaml` | GPU Pod with GPU core dumps turned on |
| `manifests/core-reader-pod.yaml` | Pod with no GPU that reads a core file |
| `manifests/target-pod.yaml` | GPU Pod running `gpu-heartbeat`, the target of `kubectl debug` |
| `tests/0.static.sh` | Static checks (pinned images, one fork commit everywhere, manifests render, copy-pasteable command blocks, no environment values) |

## Prerequisites

- A cell built with [`infra/foundation/`](../../../infra/foundation/README.md) and [`gitops/`](../../../gitops/README.md), and `kubectl` pointing at it.
- A Karpenter NodePool with NVIDIA GPUs and the NVIDIA device plugin, CUDA driver of major version 13 (the image's build reads core files and attaches to drivers of CUDA 13.x only). Verified with `g7.2xlarge` (RTX PRO 4500 Blackwell, sm_120) and driver 595.91.07. The sample programs also carry SASS for sm_80, sm_89, sm_90 and sm_100, which were not run.
- A NodePool for the build with at least 8 vCPUs, 32 GiB of memory and 60 GiB of node disk. The GPU pool above qualifies when its nodes have that disk; the build requests no GPU.
- Permission to create an ECR repository and push to it, from the machine that runs the commands (`aws ecr get-login-password`).
- `aws`, `kubectl` with `kubectl debug --profile` (verified with kubectl 1.35), `sed`, and `bash` or `zsh` (the steps were run in `zsh`).

## Permissions

| What | Needs | Why |
| --- | --- | --- |
| Reading a core file | Nothing beyond a normal Pod | The core file is a file; no process is traced |
| LLDB attaching to a process in the same container | Nothing, when the target runs as the same UID and holds no capability the debugger lacks | `kernel.yama.ptrace_scope` is 0 on the EKS Amazon Linux 2023 GPU nodes |
| LLDB attaching to a process of another UID, or of more capabilities | `SYS_PTRACE` | Linux ptrace access rules |
| `kubectl debug --target=<container>` | RBAC to update `pods/ephemeralcontainers` in the namespace; `--profile=general` adds `SYS_PTRACE` | The ephemeral container shares the target container's process namespace |
| The GPU side of a process | LLDB runs in a container that has the GPU: the GPU Pod itself (`kubectl exec`), with LLDB in its image | The NVIDIA container toolkit mounts `/dev/nvidia*` and the driver's `libcudadebugger.so.1` only into the container that was allocated the GPU. An ephemeral container of this image gets neither (measured), so `kubectl debug` gives the CPU side only |
| The build Job | Seccomp and AppArmor `Unconfined`, no privileged container | Rootless BuildKit creates its own user namespace |
| Pod Security `baseline` | Rejects `SYS_PTRACE` (`kubectl debug --profile=general`) and the build Job | Run both in a namespace that does not enforce `baseline` |
| Pod Security `restricted` | A Pod that meets it can still attach to a same-UID process on the CPU side | Measured on the CPU side only |

The image sets no `NVIDIA_VISIBLE_DEVICES`, so a container of it that was not allocated a GPU sees none: no `/dev/nvidia*` in the reader Pod on a CPU node, nor in an ephemeral container added to a GPU Pod. Images that set `NVIDIA_VISIBLE_DEVICES=all` expose every GPU of the node, including GPUs allocated to other Pods, to such a container.

## Steps

The commands run from the root of a clone of this repository, in one shell. Set the values in the first block for your cell. `BUILD_NODEPOOL` and `GPU_NODEPOOL` are names of Karpenter NodePools in it.

### 1. Set the environment

```bash
export AWS_REGION=eu-south-2
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export NAMESPACE=gpu-debug
export BUILD_NODEPOOL=g7s
export GPU_NODEPOOL=g7s
export ECR_REPOSITORY=gpu-debug
export IMAGE_TAG=lldb-ebc66f26-cuda13.2
export IMAGE=${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPOSITORY}:${IMAGE_TAG}
export CORE_DIR=$(mktemp -d)
render() { sed -e "s|__IMAGE__|${IMAGE}|g" -e "s|__NAMESPACE__|${NAMESPACE}|g" -e "s|__BUILD_NODEPOOL__|${BUILD_NODEPOOL}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL}|g" "$1"; }
cd examples/tools/gpu-debug
```

### 2. Build the image in the cluster

The build took 23 to 25 minutes on a `g7.2xlarge` (8 vCPUs), most of it compiling LLVM, clang and LLDB. The ECR login in the Secret is valid for 12 hours and is deleted after the build.

```bash
aws ecr describe-repositories --region "$AWS_REGION" --repository-names "$ECR_REPOSITORY" >/dev/null 2>&1 || aws ecr create-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-scanning-configuration scanOnPush=true
render manifests/00-namespace.yaml | kubectl apply -f -
kubectl -n "$NAMESPACE" create configmap gpu-debug-build-context --from-file=Dockerfile --from-file=src/
kubectl -n "$NAMESPACE" create secret docker-registry gpu-debug-push --docker-server="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com" --docker-username=AWS --docker-password="$(aws ecr get-login-password --region "$AWS_REGION")"
render manifests/build-job.yaml | kubectl -n "$NAMESPACE" apply -f -
until kubectl -n "$NAMESPACE" get job gpu-debug-build -o jsonpath='{.status.succeeded}{.status.failed}' | grep -q 1; do sleep 30; done
kubectl -n "$NAMESPACE" get job gpu-debug-build
kubectl -n "$NAMESPACE" logs job/gpu-debug-build | grep -E "lldb version|pushing manifest"
kubectl -n "$NAMESPACE" delete secret gpu-debug-push
```

`kubectl apply` prints a Pod Security warning for the build Job's `Unconfined` profiles (see [Permissions](#permissions)). The Job completes (`1/1`), and the last stage of the build ran `lldb --version` in the runtime image:

```text
NAME              STATUS     COMPLETIONS   DURATION   AGE
gpu-debug-build   Complete   1/1           23m        24m
#17 0.340 lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)
#19 pushing manifest for .../gpu-debug:lldb-ebc66f26-cuda13.2@sha256:... 0.2s done
```

### 3. Produce a GPU core file and read it on the GPU node

The program aborts (exit code 134) after the driver has written the core file, about 11 MB. LLDB opens the core file as a GPU target: the warp of threads 64 to 95 stopped with `Warp MMU Fault`, and `errorPC` points at the store on line 12 of `src/illegal-address.cu`. The fault is reported for the whole warp and LLDB selects its first thread (64); selecting thread 78 (thread index 77) shows the bad pointer.

```bash
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug
kubectl -n "$NAMESPACE" exec gpu-debug-core -- ls -l /cores
kubectl -n "$NAMESPACE" exec gpu-debug-core -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "thread backtrace" -o "frame variable" -o "register read PC errorPC" -o "disassemble -p -c 3" -o "thread select 78" -o "frame variable i q"
```

```text
Starting GPU coredump generation, set the CUDA_COREDUMP_SHOW_PROGRESS environment variable to 1 to enable more detailed output
command terminated with exit code 134
-rw-r--r--. 1 root root 11813868 Dec 21 01:09 illegal-address.nvcudmp
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f62ab6f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) frame variable
(int *) p = generic#0x00007f62a4200000
(int) n = 1024
(int) i = 64
(int *) q = generic#0x00007f62a4200000
(lldb) register read PC errorPC
      PC = 0x00007f62ab6f3c40 illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13
 errorPC = 0x00007f62ab6f3c10 illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12
(lldb) disassemble -p -c 3
->  0x7f62ab6f3c40 <+1600>: ERRBAR
    0x7f62ab6f3c50 <+1616>: CGAERRBAR
    0x7f62ab6f3c60 <+1632>: EXIT
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
```

A workload of your own gets the same core file by setting the `CUDA_*` variables of [`manifests/core-gpu-pod.yaml`](manifests/core-gpu-pod.yaml) and writing to a volume that outlives the Pod. Build the code with `-G` for variables, or with `-lineinfo` for lines, registers and SASS without variables.

### 4. Read the core file on a node with no GPU

The core file is copied out of the GPU Pod through the machine that runs `kubectl`, and into a Pod that has no GPU. The reader Pod landed on a `c7a.medium`, which has no `nvidia.com/gpu`, no `/dev/nvidia*` and no CUDA driver library, and LLDB reads the same threads, exception, line, variables and registers there.

```bash
kubectl -n "$NAMESPACE" cp gpu-debug-core:/cores/illegal-address.nvcudmp "$CORE_DIR/illegal-address.nvcudmp"
render manifests/core-reader-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core-reader --timeout=10m
kubectl get node "$(kubectl -n "$NAMESPACE" get pod gpu-debug-core-reader -o jsonpath='{.spec.nodeName}')" -o jsonpath='{.metadata.labels.node\.kubernetes\.io/instance-type} nvidia.com/gpu={.status.allocatable.nvidia\.com/gpu}{"\n"}'
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- bash -c 'ls /dev/nvidia* 2>&1 | head -n 1; ldconfig -p | grep -c -E "libcuda|libcudadebugger" || true'
kubectl -n "$NAMESPACE" cp "$CORE_DIR/illegal-address.nvcudmp" gpu-debug-core-reader:/cores/illegal-address.nvcudmp
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "frame variable" -o "register read PC errorPC" -o "thread select 78" -o "frame variable i q"
```

```text
c7a.medium nvidia.com/gpu=
ls: cannot access '/dev/nvidia*': No such file or directory
0
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f62ab6f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
```

### 5. Look at the CPU side of a running GPU process

`gpu-heartbeat` stands in for a stuck workload. `kubectl debug` adds an ephemeral container with this image to its Pod, sharing the process namespace of the container `app`. LLDB takes the executable through `/proc/PID/exe` and maps every file path to `/proc/PID/root/`, so that the target's own libraries (`libcuda.so.1` is mounted only into the target container) are found; it then attaches, prints the stacks of all threads and detaches without resuming in between. The process keeps running: the launch rate dropped from 953 to 911 launches per second in the second of the attach and came back.

```bash
kubectl -n "$NAMESPACE" delete pod gpu-debug-core gpu-debug-core-reader
render manifests/target-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-target --timeout=15m
kubectl -n "$NAMESPACE" debug gpu-debug-target --target=app --profile=general --image="$IMAGE" --container=lldb --attach=false -- sleep 3600
until kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath='{.status.ephemeralContainerStatuses[0].state.running.startedAt}' | grep -q .; do sleep 5; done
kubectl -n "$NAMESPACE" exec gpu-debug-target -c lldb -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "target create /proc/$pid/exe" -o "target modules search-paths add / /proc/$pid/root/" -o "process attach -p $pid" -o "thread backtrace all" -o "detach"'
sleep 10
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app | grep launches_per_s | sort -t= -k3 -n | head -n 2
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app --tail=2
```

```text
(lldb) thread backtrace all
* thread #1, name = 'gpu-heartbeat', stop reason = signal SIGSTOP
  * frame #0: 0x00007f6a5601dc1c [vdso]`___lldb_unnamed_symbol_bb0 + 108
    frame #1: 0x00007f6a55c4076d libc.so.6`clock_gettime + 29
    frame #2: 0x00007f6a50502684 libcuda.so.1`___lldb_unnamed_symbol_302660 + 36
    ...
    frame #7: 0x00007f6a5051341a libcuda.so.1`cuCtxSynchronize_v2 + 26
    frame #8: 0x000056045280c6bd gpu-heartbeat`libcudart_static_... + 141
    frame #9: 0x000056045284ad05 gpu-heartbeat`cudaDeviceSynchronize + 405
    frame #10: 0x000056045280ad73 gpu-heartbeat`main + 239
  thread #2, name = 'cuda00001400006', stop reason = signal SIGSTOP
    frame #0: 0x00007f6a55c6f3dd libc.so.6`__poll + 77
    frame #1: 0x00007f6a505038d7 libcuda.so.1`___lldb_unnamed_symbol_303790 + 327
  ...
(lldb) detach
Process 1 detached
t=8 launches_per_s=911.3
t=20 launches_per_s=953.6
t=21 launches_per_s=953.4
t=22 launches_per_s=953.3
```

Without the `search-paths` line, LLDB looks for `libcuda.so.1` in its own container, does not find it, and the frames inside the driver have no module. Do the same against a process of your own only when it was started without `CUDA_MODULE_LOADING=EAGER` (see [Known issues](#known-issues)); Python processes show C frames only, so `py-spy dump --native` is the better first look for them.

### 6. Clean up

```bash
kubectl delete namespace "$NAMESPACE"
rm -rf "$CORE_DIR"
```

The ECR repository and the image stay. Delete them with `aws ecr delete-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --force` when no longer needed.

## Debugging a small kernel interactively

Run a program that reproduces the problem under LLDB in a GPU Pod. Interactively, LLDB waits for the GPU to stop; in batch mode (`lldb -b`) it does not, so batch mode is used above for core files only. With the environment of step 1 set and the namespace in place:

```bash
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
kubectl -n "$NAMESPACE" exec -it gpu-debug-core -- lldb illegal-address-debug
```

```text
(lldb) run
gpu-debug-core: CUDA coredump is not supported with other CUDA debugging tools. Disabling coredump.
* thread #65, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=64 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7ffddf6f4710
(lldb) target list
  target #0: /opt/gpu-debug/bin/illegal-address-debug ( arch=x86_64-unknown-linux-gnu, platform=host, pid=103, state=stopped )
* target #1: NVIDIA GPU Session ( arch=nvptx64-nvidia-cuda, platform=nvgpu, pid=1, state=stopped )
(lldb) thread select 78
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
(lldb) kill
(lldb) quit
```

Delete the Pod afterwards with `kubectl -n "$NAMESPACE" delete pod gpu-debug-core`.

With the core dump variables of the Pod set, the driver turns core dumps off for a program under a debugger (the first line after `run`). A breakpoint by kernel name, set before `run`, stops all threads of the kernel at its first line (`breakpoint set -n badStore`, then `run`: `1024 thread(s) ... stop reason = breakpoint 1.1 ... at illegal-address.cu:8`). `target select 0` and `target select 1` switch between the CPU and the GPU target; `thread info -j` shows the SM, warp and lane of the selected GPU thread; `memory read -p shared ADDRESS` reads shared memory, with `global`, `local` and `generic` as the other spaces.

A Triton kernel is debugged the same way, from an image that has both Triton and this LLDB (next section): `lldb -- python3 kernel.py`, then `breakpoint set -n KERNEL_NAME` (pending until Triton loads the compiled kernel) or `breakpoint set -f kernel.py -l LINE`. The experiments behind the design note did this with Triton 3.6: kernel name, `.py` line, registers and SASS are shown, variables are not, and `TRITON_DISABLE_LINE_INFO=1` removes the `.py` lines. This example's own steps do not run Triton.

## Using LLDB from this image in another image

LLDB lives under `/opt/lldb` with relative library paths, so it can be copied into the image of a workload, for example one with PyTorch and Triton:

```dockerfile
ARG GPU_DEBUG_IMAGE
ARG WORKLOAD_IMAGE
FROM ${GPU_DEBUG_IMAGE} AS lldb
FROM ${WORKLOAD_IMAGE}
COPY --from=lldb /opt/lldb /opt/lldb
COPY --from=lldb /usr/local/cuda/bin/nvdisasm /opt/lldb/bin/nvdisasm
ENV PATH=/opt/lldb/bin:${PATH}
```

The target image needs glibc 2.39 or later and the shared libraries the runtime stage of the `Dockerfile` installs (`libpython3.12`, `libedit2`, `libncurses6`, `libxml2`, `liblzma5`, `zlib1g`); Python scripting works only with Python 3.12. Ubuntu 24.04 based images, such as the CUDA 13 images, have them. This copy is not exercised by the steps above.

## Known issues

Measured with the pinned commit on sm_120 and driver 595.91.07; the numbers and the runs behind them are in the [design note](../../../docs/design-notes/lldb-gpu-debugging.md). Items marked #49 are tracked in [#49](https://github.com/littlemex/distai-platform/issues/49).

| Issue | What happens | What to do |
| --- | --- | --- |
| An `EAGER` process does not resume after a detach (#49) | After LLDB attaches to a process started with `CUDA_MODULE_LOADING=EAGER`, even CPU-only and without continuing, the driver loads `libcudadebugger.so.1` into it at the detach and its next CUDA call (`cudaGetDevice`) blocks forever. Seen on a SGLang rollout scheduler (no timeout after 7 minutes) and a Megatron trainer rank (NCCL watchdog after 600 s, `SIGABRT` 60 s later, Ray still `RUNNING`) | Do not attach LLDB to an `EAGER` process you need to keep. Use core files for the GPU side |
| A process launching many short kernels does not resume after a GPU attach | A program launching a 0.02 ms kernel about 51,800 times per second, and a PyTorch training loop: the GPU target was not created within 181 s and the process never resumed after the detach (3 of 3). `cuda-gdb` attached to the same program without stopping it | Debug such kernels in a small program launched under LLDB, or use `cuda-gdb` |
| The GPU side of a process started the default way is not visible | The driver refuses it: `Late attaching of a debugger that does not support CUDA lazy loading is not supported.` The CPU side attaches; the process stops for about 3 s and continues | Expected: this is how step 5 stays safe |
| `CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0` hides the failure | With GPU core dumps on and this variable at 0, the driver writes the GPU core file and the program then continues: `cudaDeviceSynchronize` returns `no error` and `illegal-address-debug` exits 0 (without any core dump variable it returns `an illegal memory access was encountered` and exits 1) | Leave it unset, as `manifests/core-gpu-pod.yaml` does: the process aborts after the GPU core file is written |
| The CPU core file leaves the Pod | With the CPU core dump left on, the kernel hands the CPU core of the aborting process to the node's `kernel.core_pattern`, which on the EKS Amazon Linux 2023 GPU node is `\|/usr/lib/systemd/systemd-coredump ...`, a program on the node. `ulimit -c 0` in the container did not stop the kernel from reporting `core dumped` | Treat the node's crash handling as part of the node; this example does not change it |
| Every GPU of the process stops | Stopping one GPU of a process stops its other GPUs. Another process on another GPU of the node is not stopped | - |
| Stopping a GPU takes time | 1.7 s for 16,384 GPU threads, 25-49 s for 125,952 | Keep reproducing kernels small |
| `lldb -b` does not wait for the GPU in a live session | In batch mode the next command runs before the GPU has stopped (`Process is running`) | Use batch mode for core files only; debug live kernels interactively |
| Exceptions are not reported to the program under LLDB (#49) | After a device exception and `continue`, `cudaDeviceSynchronize` returns success | Do not rely on the program's own error handling while it runs under LLDB |
| A deleted breakpoint stops the GPU again (#49) | After `breakpoint delete -f`, the GPU stopped again for the deleted breakpoint (seen 4 times) | `continue` again, or restart the program |
| Variables | Shown for `-G` builds only; `-lineinfo` gives lines, registers and SASS. Triton kernels show no variables, and `TRITON_DISABLE_LINE_INFO=1` also removes their `.py` lines | Build the reproducer with `-G` |
| Python frames | LLDB shows `_PyEval_EvalFrameDefault`, not Python function names or lines | `py-spy dump --native` |
| Instruction stepping | 7 stepping test methods of the fork's own suite fail on sm_120 (a step during another warp's exception, `stepi` over `WARPSYNC`, `next` on a divergent branch) | Prefer breakpoints to stepping |
| `kubectl debug` and the GPU side | An ephemeral container of this image has no GPU device and no driver library, so LLDB in it sees the CPU side only. In the experiments an ephemeral container did reach the GPU side, because its image set `NVIDIA_VISIBLE_DEVICES=all` (which exposes every GPU of the node), and only after `target create /proc/PID/root/PATH` before `process attach` | Debug the GPU side from inside the GPU container, and only for `EAGER` processes you can lose (first row) |
| CUDA major version | The build reads core files and attaches to drivers of CUDA 13.x only, as the fork documents | Rebuild against the headers of another major release |

## Re-pinning

The fork is pinned in one place, the `LLVM_FORK_REPO` and `LLVM_FORK_COMMIT` build arguments of the `Dockerfile`. To move to a newer commit of the fork, or to an LLVM release once the NVIDIA backend is in one: change those two arguments, change the commit in this README and in the design note (`tests/0.static.sh` fails while they disagree), rebuild, and run steps 3 to 5 again. Check the CMake variables against the new commit's `lldb/docs/use/nvgpu-support.rst`.
