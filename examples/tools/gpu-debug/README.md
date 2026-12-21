# gpu-debug (issue #81)

An image with LLDB and its NVIDIA GPU plugin, and the manifests to use it on this platform: produce a GPU core file in a crashing GPU Pod, read it there or on a node with no GPU, debug a small kernel, and look at the CPU side of a running GPU process with `kubectl debug`.

**The NVIDIA backend of LLDB is not in an LLVM release.** LLVM 23.1 has the accelerator plugin interface, but the NVIDIA (`NVGPU`) backend exists only on a fork, [`clayborg/llvm-project`](https://github.com/clayborg/llvm-project), branch `meta-nvidia`, which changes daily. This example builds that fork at one pinned commit, [`ebc66f262920ab78385b12fb42be1c9e37a57dfb`](https://github.com/clayborg/llvm-project/tree/ebc66f262920ab78385b12fb42be1c9e37a57dfb). When the backend lands upstream, this example is re-pinned to the LLVM release (see [Re-pinning](#re-pinning)).

**This is an example, not part of the platform.** It lives under `examples/`, not `gitops/` (see [`../../../AGENTS.md`](../../../AGENTS.md) section 3): nothing in `infra/foundation/` or `gitops/` depends on it, and nothing here is delivered to a cell.

**The debugger is specific to the accelerator.** It is one of the parts that [`../../../AGENTS.md`](../../../AGENTS.md) section 5 keeps separate per accelerator type; no comparable GPU-side debugger was found for AWS Trainium or Inferentia in the AWS Neuron SDK documentation, so this example has no Neuron counterpart.

The measurements behind every statement about what works and what does not are in [`docs/design-notes/lldb-gpu-debugging.md`](../../../docs/design-notes/lldb-gpu-debugging.md).

## What it is for, and what it is not for

| Use it for | How |
| --- | --- |
| Post-mortem analysis of a GPU crash | Set `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1` and `CUDA_COREDUMP_FILE` on the workload; the driver writes a GPU core file when a kernel raises an exception (illegal address, device `assert`). LLDB shows the faulting warp, the source line of the error PC, registers, global memory, SASS, and variables of a `-G` build. The core file can be read on a node with no GPU |
| Debugging a small kernel that reproduces a problem, including a Triton kernel | Run the program under LLDB in a GPU Pod: breakpoints by kernel name or source line (`.cu`, or `.py` for Triton), warps and lanes, registers, memory, instruction step |
| The CPU side of a process that seems stuck | `kubectl debug` attaches an ephemeral container with LLDB to the Pod, takes the native stacks of every thread and detaches; the process continues |

**Do not attach it to a live training or inference process that was started with `CUDA_MODULE_LOADING=EAGER`, which is the only way LLDB sees the GPU side of a running process.** With the backend at this commit, such a process did not reliably resume after LLDB detached from it: in the RL runs of issue #81, a SGLang rollout scheduler and a Megatron trainer rank 0, each attached on the CPU side only and detached without resuming, blocked forever in their next CUDA call, and another trainer rank 0, which kept training after a GPU attach and a CPU-only attach, blocked after 20 further stop-and-continue cycles; of small programs attached on the GPU side, the 5 with kernels of 0.53 ms or longer resumed and the 3 that launched 0.02 ms kernels or ran a PyTorch training loop did not. Why some processes resumed is not known. The measurements are in the [design note](../../../docs/design-notes/lldb-gpu-debugging.md#eager-processes-after-an-attach) and tracked in [#49](https://github.com/littlemex/distai-platform/issues/49). For the Python stacks of a running job use `py-spy dump --nonblocking`; for a collective that hangs, PyTorch's Flight Recorder; for live GPU debugging on NVIDIA, `cuda-gdb`.

## What is in this directory

| Path | What it is |
| --- | --- |
| `Dockerfile` | Two stages. `build`: the CUDA development image (digest-pinned) compiles LLDB (Release, Python scripting, `LLDB_ENABLE_NVGPU_PLUGIN=ON`) and the two sample programs. `runtime`: Ubuntu 24.04 (digest-pinned) with only the libraries LLDB needs and `nvdisasm`; the build fails if `lldb` or `import lldb` cannot start there |
| `src/illegal-address.cu` | One thread of a kernel stores through address `0x10` (`Warp MMU Fault`). Built as `illegal-address-debug` (`-G`, with variables) and `illegal-address` (`-lineinfo`) |
| `src/gpu-heartbeat.cu` | Launches a kernel in a loop and prints its launch rate once per second; stands in for a running GPU workload |
| `manifests/00-namespace.yaml` | The namespace; Pod Security `warn` and `audit` at `baseline` |
| `manifests/build-job.yaml` | Rootless BuildKit Job that builds the `Dockerfile` in the cluster and pushes it to Amazon ECR, in the way of the miles example's [`buildkit-job.yaml`](https://github.com/awslabs/awsome-distributed-ai/blob/f29a252a946b35f0f51343d22a18b753ad58e25d/examples/training/miles/kubernetes/buildkit-job.yaml) in `awslabs/awsome-distributed-ai` |
| `manifests/core-gpu-pod.yaml` | GPU Pod with GPU core dumps turned on |
| `manifests/core-reader-pod.yaml` | Pod with no GPU that reads a core file |
| `manifests/target-pod.yaml` | GPU Pod running `gpu-heartbeat`, the target of `kubectl debug` |
| `tests/0.static.sh` | Static checks (pinned images, one fork commit everywhere, manifests render, security contexts, copy-pasteable command blocks, no environment values). Run `bash examples/tools/gpu-debug/tests/0.static.sh` from the root of a clone; it needs `python3` with PyYAML, `shellcheck` and `npx`, and fails when one is missing |

## Prerequisites

- A cell built with [`infra/foundation/`](../../../infra/foundation/README.md) and [`gitops/`](../../../gitops/README.md), and `kubectl` pointing at it.
- A Karpenter NodePool with NVIDIA GPUs and the NVIDIA device plugin, CUDA driver of major version 13 (the image's build reads core files and attaches to drivers of CUDA 13.x only), whose nodes carry the taint `nvidia.com/gpu:NoSchedule`. The GPU Pods tolerate that taint; the reader Pod does not, and the taint is what keeps it off GPU nodes. Verified with `g7.2xlarge` (RTX PRO 4500 Blackwell, sm_120) and driver 595.91.07. The sample programs also carry SASS for sm_80, sm_89, sm_90 and sm_100, which were not run.
- A NodePool for the build whose nodes have at least 8 vCPUs, 32 GiB of memory and 20 GiB of allocatable ephemeral storage. The build requests no GPU, so a CPU NodePool is the better choice when it has such nodes. The cell used for the verification had none (its CPU NodePool's nodes have a 20 GiB root volume), so `BUILD_NODEPOOL` below is the GPU NodePool, and the build holds a GPU node for its duration.
- Permission to create an ECR repository and push to it, from the machine that runs the commands (`aws ecr get-login-password`).
- `aws`, `kubectl` (verified with kubectl 1.37.4 against Amazon EKS 1.37), `sed`, `base64`, `tr`, and `bash` or `zsh` (the steps were run in `zsh`).

## Permissions

| What | Needs | Why |
| --- | --- | --- |
| The three Pods (`core-gpu-pod`, `core-reader-pod`, `target-pod`) | A namespace that allows Pod Security `restricted`: they run as UID 1000 (the image's `ubuntu` user) with no capabilities, no privilege escalation, seccomp `RuntimeDefault`, and no service account token | Steps 3 to 5 and the interactive session were run with these settings in a namespace enforcing `restricted` |
| Reading a core file | Nothing beyond such a Pod | The core file is a file; no process is traced |
| LLDB attaching to a process in the same container, or from a `kubectl debug` container | No capability, when the target runs as the same UID and holds no capability the debugger lacks | `kernel.yama.ptrace_scope` is 0 on the EKS Amazon Linux 2023 GPU nodes. The pod-level `runAsUser` applies to the ephemeral container too, so step 5 uses `--profile=restricted` |
| LLDB attaching to a process of another UID, or of more capabilities | `SYS_PTRACE` (`kubectl debug --profile=general`), which Pod Security `baseline` rejects | Linux ptrace access rules |
| `kubectl debug --target=CONTAINER` | RBAC to update `pods/ephemeralcontainers` in the namespace | The ephemeral container shares the target container's process namespace |
| Launching a program under LLDB with seccomp `RuntimeDefault` | `settings set target.disable-aslr false` before `run` | LLDB turns address randomization off with `personality()`, which the profile rejects: `personality set failed: Operation not permitted` |
| The GPU side of a process | LLDB runs in a container that has the GPU: the GPU Pod itself (`kubectl exec`), with LLDB in its image | The NVIDIA container toolkit mounts `/dev/nvidia*` and the driver's `libcudadebugger.so.1` only into the container that was allocated the GPU. An ephemeral container of this image gets neither (measured), so `kubectl debug` gives the CPU side only |
| The build Job | Seccomp and AppArmor `Unconfined` and `allowPrivilegeEscalation: true`, UID 1000, no privileged container, no service account token | Rootless BuildKit creates its own user namespace, with the setuid `newuidmap` and `newgidmap`. Pod Security `baseline` rejects the `Unconfined` profiles, so run the build in a namespace that does not enforce `baseline` |

The image sets no `NVIDIA_VISIBLE_DEVICES`, so a container of it that was not allocated a GPU sees none: no `/dev/nvidia*` in the reader Pod on a CPU node, nor in an ephemeral container added to a GPU Pod. Images that set `NVIDIA_VISIBLE_DEVICES=all` expose every GPU of the node, including GPUs allocated to other Pods, to such a container.

## Steps

The commands run from the root of a clone of this repository, in one shell. Set the values in the first block for your cell. `BUILD_NODEPOOL` and `GPU_NODEPOOL` are names of Karpenter NodePools in it. `NAMESPACE` must be a namespace for this example only: step 2 labels it and step 6 deletes it with everything in it. A value that is empty stops the commands that use it (`${VAR:?}`), and every step can be run again.

The outputs below are from one run of these steps from a fresh clone of this repository on 2026-12-21 (02:47 to 03:27 UTC), in `zsh` with kubectl 1.37.4, with `NAMESPACE=gpu-debug-verify` and an `ECR_REPOSITORY` of the cell, and nothing else changed in the first block. Lines that are left out are marked `...`.

### 1. Set the environment

```bash
export AWS_REGION=eu-south-2
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
: "${AWS_ACCOUNT_ID:?}"
export AWS_ACCOUNT_ID
export NAMESPACE=gpu-debug
export BUILD_NODEPOOL=g7s
export GPU_NODEPOOL=g7s
export ECR_REPOSITORY=gpu-debug
export IMAGE_TAG=lldb-ebc66f26-cuda13.2
export REGISTRY=${AWS_ACCOUNT_ID:?}.dkr.ecr.${AWS_REGION:?}.amazonaws.com
export IMAGE=${REGISTRY:?}/${ECR_REPOSITORY:?}:${IMAGE_TAG:?}
export CORE_DIR=$(mktemp -d)
render() { sed -e "s|__IMAGE__|${IMAGE:?}|g" -e "s|__NAMESPACE__|${NAMESPACE:?}|g" -e "s|__BUILD_NODEPOOL__|${BUILD_NODEPOOL:?}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL:?}|g" "$1"; }
cd examples/tools/gpu-debug
```

### 2. Build the image in the cluster

The build took 23 to 25 minutes on a `g7.2xlarge` (8 vCPUs), most of it compiling LLVM, clang and LLDB, and used at most 14.1 GiB of ephemeral storage; the Job requests 20 GiB. The registry login reaches `kubectl` on standard input, never on a command line, as a Docker config in the Secret `gpu-debug-push`; it is valid for 12 hours and is deleted after the build. If the build fails, `kubectl wait` returns only at its timeout; `kubectl -n "$NAMESPACE" get job gpu-debug-build` in another shell shows `Failed`, and `kubectl -n "$NAMESPACE" logs job/gpu-debug-build` the reason.

```bash
aws ecr describe-repositories --region "$AWS_REGION" --repository-names "$ECR_REPOSITORY" >/dev/null 2>&1 || aws ecr create-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-scanning-configuration scanOnPush=true
render manifests/00-namespace.yaml | kubectl apply -f -
kubectl -n "$NAMESPACE" create configmap gpu-debug-build-context --from-file=Dockerfile --from-file=src/ --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
ECR_TOKEN=$(aws ecr get-login-password --region "$AWS_REGION")
: "${ECR_TOKEN:?}" && printf '{"auths":{"%s":{"auth":"%s"}}}' "$REGISTRY" "$(printf 'AWS:%s' "$ECR_TOKEN" | base64 | tr -d '\n')" | kubectl -n "$NAMESPACE" create secret generic gpu-debug-push --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
unset ECR_TOKEN
kubectl -n "$NAMESPACE" delete job gpu-debug-build --ignore-not-found
render manifests/build-job.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/gpu-debug-build --timeout=60m && kubectl -n "$NAMESPACE" get job gpu-debug-build && kubectl -n "$NAMESPACE" logs job/gpu-debug-build | grep -E "lldb version|pushing manifest"
kubectl -n "$NAMESPACE" delete secret gpu-debug-push
```

`kubectl apply` prints a Pod Security warning for the build Job's `Unconfined` profiles (see [Permissions](#permissions)). The Job completes (`1/1`), and the last stage of the build ran `lldb --version` in the runtime image (the `grep` matches it twice, and the push line twice; the registry host is replaced by `...` here):

```text
job.batch/gpu-debug-build condition met
NAME              STATUS     COMPLETIONS   DURATION   AGE
gpu-debug-build   Complete   1/1           23m        23m
#17 0.479 lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)
#17 0.702 lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)
#19 pushing manifest for .../gpu-debug:lldb-ebc66f26-cuda13.2@sha256:481c98eff9584a3fa53fe96876b08cdeb42874a772521197a428d43a5e541046
#19 pushing manifest for .../gpu-debug:lldb-ebc66f26-cuda13.2@sha256:481c98eff9584a3fa53fe96876b08cdeb42874a772521197a428d43a5e541046 0.2s done
```

### 3. Produce a GPU core file and read it on the GPU node

The program aborts (exit code 134) after the driver has written the core file, about 11 MB. LLDB opens the core file as a GPU target: the warp of threads 64 to 95 stopped with `Warp MMU Fault`, and `errorPC` points at the store on line 12 of `src/illegal-address.cu`. The fault is reported for the whole warp and LLDB selects its first thread (64); selecting thread 78 (thread index 77) shows the bad pointer. In batch mode LLDB prints the status of `thread select` after the next command's output.

```bash
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug
kubectl -n "$NAMESPACE" exec gpu-debug-core -- ls -l /cores
kubectl -n "$NAMESPACE" exec gpu-debug-core -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "thread backtrace" -o "frame variable" -o "register read PC errorPC" -o "disassemble -p -c 3" -o "thread select 78" -o "frame variable i q"
```

```text
pod/gpu-debug-core created
pod/gpu-debug-core condition met
Starting GPU coredump generation, set the CUDA_COREDUMP_SHOW_PROGRESS environment variable to 1 to enable more detailed output
command terminated with exit code 134
total 11540
-rw-r--r--. 1 ubuntu ubuntu 11813868 Dec 21 03:12 illegal-address.nvcudmp
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f17a36f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) thread backtrace
* thread #65, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=64 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f17a36f3c10
  * frame #0: 0x00007f17a36f3c40 illegal-address.cubin`badStore(p=generic#0x00007f179c200000, n=1024) at illegal-address.cu:13
(lldb) frame variable
(int *) p = generic#0x00007f179c200000
(int) n = 1024
(int) i = 64
(int *) q = generic#0x00007f179c200000
(lldb) register read PC errorPC
      PC = 0x00007f17a36f3c40 illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13  illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13
 errorPC = 0x00007f17a36f3c10 illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12  illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12
(lldb) disassemble -p -c 3
illegal-address.cubin`badStore:
->  0x7f17a36f3c40 <+1600>: ERRBAR
    0x7f17a36f3c50 <+1616>: CGAERRBAR
    0x7f17a36f3c60 <+1632>: EXIT
(lldb) thread select 78
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
* thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f17a36f3c10
    frame #0: 0x00007f17a36f3c40 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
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
tar: Removing leading `/' from member names
pod/gpu-debug-core-reader created
pod/gpu-debug-core-reader condition met
c7a.medium nvidia.com/gpu=
ls: cannot access '/dev/nvidia*': No such file or directory
0
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f17a36f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) frame variable
(int *) p = generic#0x00007f179c200000
(int) n = 1024
(int) i = 64
(int *) q = generic#0x00007f179c200000
(lldb) register read PC errorPC
      PC = 0x00007f17a36f3c40 illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13  illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13
 errorPC = 0x00007f17a36f3c10 illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12  illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12
(lldb) thread select 78
* thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f17a36f3c10
    frame #0: 0x00007f17a36f3c40 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
```

### 5. Look at the CPU side of a running GPU process

`gpu-heartbeat` stands in for a stuck workload. `kubectl debug --profile=restricted` adds an ephemeral container with this image to its Pod, sharing the process namespace of the container `app` and running as the same UID with no capabilities. LLDB takes the executable through `/proc/PID/exe` and maps every file path to `/proc/PID/root/`, so that the target's own libraries (`libcuda.so.1` is mounted only into the target container) are found; it then attaches, prints the stacks of all threads and detaches without resuming in between. The process keeps running. LLDB stops it from the attach to the detach, for 0.047 s (median of 5 attaches in a row); in the second of the attach the launch rate dropped from 953 to 912 launches per second, and it came back. The stop time was measured separately, with the same commands and timestamps around the attach, in the design note's [measurements with the example's image](../../../docs/design-notes/lldb-gpu-debugging.md#measurements-with-the-examples-image).

```bash
kubectl -n "$NAMESPACE" delete pod gpu-debug-core gpu-debug-core-reader
render manifests/target-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-target --timeout=15m
kubectl -n "$NAMESPACE" debug gpu-debug-target --target=app --profile=restricted --image="$IMAGE" --container=lldb --attach=false -- sleep 3600
until kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath='{.status.ephemeralContainerStatuses[0].state.running.startedAt}' | grep -q .; do sleep 5; done
kubectl -n "$NAMESPACE" exec gpu-debug-target -c lldb -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "target create /proc/$pid/exe" -o "target modules search-paths add / /proc/$pid/root/" -o "process attach -p $pid" -o "thread backtrace all" -o "detach"'
sleep 10
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app | grep launches_per_s | sort -t= -k3 -n | head -n 2
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app --tail=2
```

```text
pod "gpu-debug-core" deleted from gpu-debug-verify namespace
pod "gpu-debug-core-reader" deleted from gpu-debug-verify namespace
pod/gpu-debug-target created
pod/gpu-debug-target condition met
Targeting container "app". If you don't see processes from this container it may be because the container runtime doesn't support this feature.
(lldb) target create /proc/1/exe
Current executable set to '/proc/1/exe' (x86_64).
(lldb) target modules search-paths add / /proc/1/root/
(lldb) process attach -p 1
warning: Executable binary changed from "/proc/1/exe" to "/opt/gpu-debug/bin/gpu-heartbeat".
Process 1 stopped
* thread #1, name = 'gpu-heartbeat', stop reason = signal SIGSTOP
...
(lldb) thread backtrace all
* thread #1, name = 'gpu-heartbeat', stop reason = signal SIGSTOP
  * frame #0: 0x00007f088e964c1c [vdso]`___lldb_unnamed_symbol_bb0 + 108
    frame #1: 0x00007f088e58776d libc.so.6`clock_gettime + 29
    frame #2: 0x00007f0888d02684 libcuda.so.1`___lldb_unnamed_symbol_302660 + 36
...
    frame #7: 0x00007f0888d1341a libcuda.so.1`cuCtxSynchronize_v2 + 26
    frame #8: 0x000055b787db96bd gpu-heartbeat`libcudart_static_ff466e58390a44a174cd1b2084ede65f6033356c + 141
    frame #9: 0x000055b787df7d05 gpu-heartbeat`cudaDeviceSynchronize + 405
    frame #10: 0x000055b787db7d73 gpu-heartbeat`main + 239
...
  thread #2, name = 'cuda00001400006', stop reason = signal SIGSTOP
    frame #0: 0x00007f088e5b63dd libc.so.6`__poll + 77
    frame #1: 0x00007f0888d038d7 libcuda.so.1`___lldb_unnamed_symbol_303790 + 327
...
(lldb) detach
Process 1 detached
t=8 launches_per_s=912.2
t=4 launches_per_s=953.0
t=21 launches_per_s=953.3
t=22 launches_per_s=953.3
```

Without the `search-paths` line, LLDB looks for `libcuda.so.1` in its own container, does not find it, and the frames inside the driver have no module. Do the same against a process of your own only when it was started without `CUDA_MODULE_LOADING=EAGER` (see [Known issues](#known-issues)); Python processes show C frames only, so `py-spy dump --native` is the better first look for them.

### 6. Clean up

This deletes the namespace and everything in it, which is why `NAMESPACE` has to be a namespace for this example only.

```bash
kubectl delete namespace "$NAMESPACE"
rm -rf "$CORE_DIR"
```

The ECR repository and the image stay. Delete them with `aws ecr delete-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --force` when no longer needed.

## Debugging a small kernel interactively

Run a program that reproduces the problem under LLDB in a GPU Pod. Interactively, LLDB waits for a running GPU to stop before it reads the next command; in batch mode (`lldb -b`) it does not. The steps above use batch mode only where nothing has to wait for the GPU: core files, and the CPU side of a live process in step 5. `settings set target.disable-aslr false` is needed because the Pod's seccomp profile rejects the call with which LLDB turns address randomization off (see [Permissions](#permissions)). With the environment of step 1 set:

```bash
render manifests/00-namespace.yaml | kubectl apply -f -
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
kubectl -n "$NAMESPACE" exec -it gpu-debug-core -- lldb -o "settings set target.disable-aslr false" illegal-address-debug
```

```text
(lldb) target create "illegal-address-debug"
Current executable set to '/opt/gpu-debug/bin/illegal-address-debug' (x86_64).
(lldb) settings set target.disable-aslr false
(lldb) run
Process 74 launched: '/opt/gpu-debug/bin/illegal-address-debug' (x86_64)
gpu-debug-core: CUDA coredump is not supported with other CUDA debugging tools. Disabling coredump.
Target 0: (illegal-address-debug) stopped.
(lldb) Process 1 stopped
* thread #65, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=64 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f02a76f4710
    frame #0: 0x00007f02a76f4740 illegal-address.cubin`badStore(p=generic#0x00007f02a0a00000, n=1024) at illegal-address.cu:13
target list
Current targets:
  target #0: /opt/gpu-debug/bin/illegal-address-debug ( arch=x86_64-unknown-linux-gnu, platform=host, pid=74, state=stopped )
* target #1: NVIDIA GPU Session ( arch=nvptx64-nvidia-cuda, platform=nvgpu, pid=1, state=stopped )
(lldb) thread select 78
(lldb) * thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f02a76f4710
    frame #0: 0x00007f02a76f4740 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
(lldb) kill
Process 1 detached
(lldb) quit
Quitting LLDB will kill one or more processes. Do you really want to proceed: [Y/n]
```

The commands after `run` were typed at the prompt. LLDB prints its prompt before the GPU target reports the stop, so the stop and some of the typed commands appear after `(lldb)` on the same line. `kill` with the GPU target selected ends the GPU session (`Process 1 detached`); `quit` then asks before it kills the CPU process, and `Y` ends LLDB. Delete the namespace afterwards with `kubectl delete namespace "$NAMESPACE"`.

With the core dump variables of the Pod set, the driver turns core dumps off for a program under a debugger (`CUDA coredump is not supported with other CUDA debugging tools`). A breakpoint by kernel name, set before `run`, stops all threads of the kernel at its first line (in the same run, a second session with `breakpoint set -n badStore` before `run`, then `thread list`: `1024 thread(s): blockIdx(x=[0...3] y=0 z=0) threadIdx(x=[0...255] y=0 z=0), stop reason = breakpoint 1.1`, at `illegal-address.cu:8`). `target select 0` and `target select 1` switch between the CPU and the GPU target; `thread info -j` shows the SM, warp and lane of the selected GPU thread; `memory read -p shared ADDRESS` reads shared memory, with `global`, `local` and `generic` as the other spaces.

A Triton kernel is debugged the same way, from an image that has both Triton and this LLDB (next section): `lldb -- python3 kernel.py`, then `breakpoint set -n KERNEL_NAME` (pending until Triton loads the compiled kernel) or `breakpoint set -f kernel.py -l LINE`. The experiments behind the design note did this with Triton 3.6: kernel name, `.py` line, registers and SASS are shown, variables are not, and `TRITON_DISABLE_LINE_INFO=1` removes the `.py` lines. This example's own steps do not run Triton.

## Using LLDB from this image in another image

**Not verified: the copy below was not built or run.** LLDB lives under `/opt/lldb` with relative library paths, so it can be copied into the image of a workload, for example one with PyTorch and Triton:

```dockerfile
ARG GPU_DEBUG_IMAGE
ARG WORKLOAD_IMAGE
FROM ${GPU_DEBUG_IMAGE} AS lldb
FROM ${WORKLOAD_IMAGE}
COPY --from=lldb /opt/lldb /opt/lldb
COPY --from=lldb /usr/local/cuda/bin/nvdisasm /opt/lldb/bin/nvdisasm
ENV PATH=/opt/lldb/bin:${PATH}
```

The target image needs glibc 2.39 or later and the shared libraries the runtime stage of the `Dockerfile` installs (`libpython3.12t64`, `libedit2`, `libncurses6`, `libncursesw6`, `libxml2`, `liblzma5`, `zlib1g`); Python scripting works only with Python 3.12. Ubuntu 24.04 based images, such as the CUDA 13 images, are expected to have them; the runtime stage's `ldd` check in the `Dockerfile` is the way to confirm it for another image.

## Known issues

Measured with the pinned commit on sm_120 and driver 595.91.07; the numbers and the runs behind them are in the [design note](../../../docs/design-notes/lldb-gpu-debugging.md). Items marked #49 are tracked in [#49](https://github.com/littlemex/distai-platform/issues/49).

| Issue | What happens | What to do |
| --- | --- | --- |
| An `EAGER` process may not resume after a detach (#49) | See the paragraph at the top of this README. The two RL processes that blocked did so in `cudaGetDevice`, waiting inside `libcudadebugger.so.1`, which the driver had loaded into them at the detach. The SGLang scheduler never timed out (7 minutes); the trainer rank was caught by the NCCL watchdog after 600 s, got `SIGABRT` 60 s later, while Ray still showed the job `RUNNING` 3 minutes after that. On the small programs that did not resume, the GPU target was not created within 181 s; `cuda-gdb` attached to the same 0.02 ms program without stopping it | Do not attach LLDB to an `EAGER` process you need to keep. Use core files for the GPU side |
| The GPU side of a process started the default way is not visible | The driver refuses it: `Late attaching of a debugger that does not support CUDA lazy loading is not supported.` The CPU side attaches and the process continues after the detach. It is stopped from the attach to the detach: 0.047 s for `gpu-heartbeat` (step 5), 2.9 s for a SGLang scheduler and 3.0 s for a Megatron trainer rank 0 | Expected: this is how step 5 stays safe. Size the stop against the job's own timeouts |
| `CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0` hides the failure | With GPU core dumps on and this variable at 0, the driver writes the GPU core file and the program then continues: `cudaDeviceSynchronize` returns `no error` and `illegal-address-debug` exits 0 (without any core dump variable it returns `an illegal memory access was encountered` and exits 1) | Leave it unset, as `manifests/core-gpu-pod.yaml` does: the process aborts after the GPU core file is written |
| The CPU core file leaves the Pod | With the CPU core dump left on, the kernel hands the CPU core of the aborting process to the node's `kernel.core_pattern`, which on the EKS Amazon Linux 2023 GPU node is `\|/usr/lib/systemd/systemd-coredump ...`, a program on the node. `ulimit -c 0` in the container did not stop the kernel from reporting `core dumped` | Treat the node's crash handling as part of the node; this example does not change it |
| Every GPU of the process stops | Stopping one GPU of a process stops its other GPUs. Another process on another GPU of the node is not stopped | - |
| Stopping a GPU takes time | 1.7 s for 16,384 GPU threads, 25-49 s for 125,952 | Keep reproducing kernels small |
| `lldb -b` does not wait for the GPU in a live session | In batch mode the next command runs before a running GPU has stopped (`Process is running`) | Use batch mode for core files and for the CPU side of a process (step 5); debug live GPU kernels interactively |
| Exceptions are not reported to the program under LLDB (#49) | After a device exception and `continue`, `cudaDeviceSynchronize` returns success | Do not rely on the program's own error handling while it runs under LLDB |
| A deleted breakpoint stops the GPU again (#49) | After `breakpoint delete -f`, the GPU stopped again for the deleted breakpoint (seen 4 times) | `continue` again, or restart the program |
| Variables | Shown for `-G` builds only; `-lineinfo` gives lines, registers and SASS. Triton kernels show no variables, and `TRITON_DISABLE_LINE_INFO=1` also removes their `.py` lines | Build the reproducer with `-G` |
| Python frames | LLDB shows `_PyEval_EvalFrameDefault`, not Python function names or lines | `py-spy dump --native` |
| Instruction stepping | 7 stepping test methods of the fork's own suite fail on sm_120 (a step during another warp's exception, `stepi` over `WARPSYNC`, `next` on a divergent branch) | Prefer breakpoints to stepping |
| `kubectl debug` and the GPU side | An ephemeral container of this image has no GPU device and no driver library, so LLDB in it sees the CPU side only. In the experiments an ephemeral container did reach the GPU side, because its image set `NVIDIA_VISIBLE_DEVICES=all` (which exposes every GPU of the node), and only after `target create /proc/PID/root/PATH` before `process attach` | Debug the GPU side from inside the GPU container, and only for `EAGER` processes you can lose (first row) |
| CUDA major version | The build reads core files and attaches to drivers of CUDA 13.x only, as the fork documents | Rebuild against the headers of another major release |

## Re-pinning

The fork is pinned in one place, the `LLVM_FORK_REPO` and `LLVM_FORK_COMMIT` build arguments of the `Dockerfile`. To move to a newer commit of the fork, or to an LLVM release once the NVIDIA backend is in one: change those two arguments, change the commit in this README and in the design note (`tests/0.static.sh` fails while they disagree), rebuild, and run steps 3 to 5 again. Check the CMake variables against the new commit's `lldb/docs/use/nvgpu-support.rst` (for the pinned commit: [`nvgpu-support.rst`](https://github.com/clayborg/llvm-project/blob/ebc66f262920ab78385b12fb42be1c9e37a57dfb/lldb/docs/use/nvgpu-support.rst)).

The build fetches the pinned commit by its SHA from the fork. If the `meta-nvidia` branch is rebased or force-pushed so that no branch or tag of the fork contains the commit any more, GitHub may stop serving it and the build's `git fetch` fails. Then re-pin to a commit the fork still contains, or push the commit to a repository you control and set `LLVM_FORK_REPO` to it.
