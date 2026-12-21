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
| Debugging a small kernel that reproduces a problem | Run the program under LLDB in a GPU Pod: breakpoints by kernel name or `.cu` source line, warps and lanes, registers, memory, instruction step |
| The CPU side of a process that seems stuck | `kubectl debug` attaches an ephemeral container with LLDB to the Pod, takes the native stacks of every thread and detaches; the process continues. Only a process that runs as the same non-root UID as the ephemeral container (the Pod's `runAsUser`, or UID 1000, the image's `USER`) can be reached; a target that runs as root or as another UID cannot |

**Do not attach it to a live training or inference process that was started with `CUDA_MODULE_LOADING=EAGER`, which is the only way LLDB sees the GPU side of a running process.** With the backend at this commit, processes started with both `CUDA_MODULE_LOADING=EAGER` and `CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1` (the two variables were not separated) did not reliably resume after LLDB detached from them; the [design note's answer](../../../docs/design-notes/lldb-gpu-debugging.md#answer) says which processes blocked and which resumed, and the measurements are in [EAGER processes after an attach](../../../docs/design-notes/lldb-gpu-debugging.md#eager-processes-after-an-attach), tracked in [#49](https://github.com/littlemex/distai-platform/issues/49). Step 5 refuses to attach to a process whose environment sets either variable. For the Python stacks of a running job use `py-spy dump --nonblocking`; for a collective that hangs, PyTorch's Flight Recorder; for live GPU debugging on NVIDIA, `cuda-gdb`.

## What is in this directory

| Path | What it is |
| --- | --- |
| `Dockerfile` | Two stages. `build`: the CUDA development image (digest-pinned) compiles LLDB (Release, Python scripting, `LLDB_ENABLE_NVGPU_PLUGIN=ON`) and the two sample programs. `runtime`: Ubuntu 24.04 (digest-pinned) with only the libraries LLDB needs and `nvdisasm`; the build fails if `lldb` or `import lldb` cannot start there |
| `src/illegal-address.cu` | One thread of a kernel (global index 77) stores through the pointer `0x10` at index 77, that is to address `0x10 + 77 * 4` = `0x144` (`Warp MMU Fault`). Built as `illegal-address-debug` (`-G`, with variables) and `illegal-address` (`-lineinfo`) |
| `src/gpu-heartbeat.cu` | Launches a kernel in a loop and prints its launch rate once per second; stands in for a running GPU workload |
| `manifests/00-namespace.yaml` | The namespace; Pod Security `warn` and `audit` at `baseline` |
| `manifests/build-job.yaml` | Rootless BuildKit Job that builds the `Dockerfile` in the cluster and pushes it to Amazon ECR. The miles example's [`buildkit-job.yaml`](https://github.com/awslabs/awsome-distributed-ai/blob/f29a252a946b35f0f51343d22a18b753ad58e25d/examples/training/miles/kubernetes/buildkit-job.yaml) in `awslabs/awsome-distributed-ai` also builds in the cluster, but with a privileged, non-rootless BuildKit |
| `manifests/core-gpu-pod.yaml` | GPU Pod with GPU core dumps turned on |
| `manifests/core-reader-pod.yaml` | Pod with no GPU that reads a core file |
| `manifests/target-pod.yaml` | GPU Pod running `gpu-heartbeat`, the target of `kubectl debug` |
| `tests/0.static.sh` | Static checks (pinned images, one fork commit everywhere, manifests render, security contexts, copy-pasteable command blocks, no environment values). Run `bash examples/tools/gpu-debug/tests/0.static.sh` from the root of a clone; it needs `python3` with PyYAML, `shellcheck` and `npx`, and fails when one is missing |

## Prerequisites

- A cell built with [`infra/foundation/`](../../../infra/foundation/README.md) and [`gitops/`](../../../gitops/README.md), and `kubectl` pointing at it.
- A Karpenter NodePool with NVIDIA GPUs and the NVIDIA device plugin, CUDA driver of major version 13 (the image's build reads core files and attaches to drivers of CUDA 13.x only), whose nodes carry the taint `nvidia.com/gpu:NoSchedule`. The GPU Pods tolerate that taint; the reader Pod does not, and the taint is what keeps it off GPU nodes. Verified with `g7.2xlarge` (RTX PRO 4500 Blackwell, sm_120) and driver 595.91.07. The sample programs also carry SASS for sm_80, sm_89, sm_90 and sm_100, which were not run, and no code for GPUs below sm_80. The image is built for x86_64 only (LLDB with the `X86` and `NVPTX` targets); arm64 nodes were not tried.
- A NodePool for the build whose nodes have at least 8 vCPUs, 32 GiB of memory and 20 GiB of allocatable ephemeral storage. The build requests no GPU, so a CPU NodePool is the better choice when it has such nodes. On the cell used for the verification, Karpenter found no instance type for the Job's requests (6 vCPUs, 24 GiB of memory, 20 GiB of ephemeral storage) in the CPU NodePool (instance categories `c`, `m`, `r`, a NodePool limit of 8 vCPUs, the default 20 GiB root volume), so `BUILD_NODEPOOL` below is the GPU NodePool, and the build holds a GPU node for its duration.
- Permission to create an ECR repository and push to it, from the machine that runs the commands (`aws ecr get-login-password`).
- `aws`, `kubectl` (verified with kubectl 1.37.4 against Amazon EKS 1.37), `sed`, `base64`, `tr`, and `bash` (the steps were run in GNU `bash` 5.2).

## Permissions

| What | Needs | Why |
| --- | --- | --- |
| Creating and deleting the namespace (steps 2 and 6), reading the reader Pod's Node (step 4) | Cluster-scoped RBAC: `get`, `create` and `delete` on `namespaces`, `get` on `nodes`. Expected to be held by a cluster administrator. Without them, an administrator applies `manifests/00-namespace.yaml` and later deletes the namespace, and the `kubectl get node` line of step 4 is left out | Namespaces and Nodes are not namespaced |
| Everything else in the steps | Namespace-scoped RBAC in `NAMESPACE`: `get`, `list`, `watch`, `create`, `patch` and `delete` on `configmaps`, `secrets`, `jobs` and `pods`; `get` on `pods/log`; `create` on `pods/exec` (also used by `kubectl cp`); `patch` on `pods/ephemeralcontainers` | Derived from the commands of steps 2 to 5; the verification ran as a cluster administrator, not with a role this narrow |
| The three Pods (`core-gpu-pod`, `core-reader-pod`, `target-pod`) | A namespace that allows Pod Security `restricted`: they run as UID 1000 (the image's `ubuntu` user, also the image's `USER`) with no capabilities, no privilege escalation, seccomp `RuntimeDefault`, and no service account token | Steps 3 to 5 and the interactive session were run with these settings in a namespace enforcing `restricted` |
| Reading a core file | Nothing beyond such a Pod | The core file is a file; no process is traced |
| LLDB attaching to a process in the same container, or from a `kubectl debug` container | No capability, when the target runs as the same UID and holds no capability the debugger lacks, and the node's `kernel.yama.ptrace_scope` is 0 | `kernel.yama.ptrace_scope` was 0 on the EKS Amazon Linux 2023 GPU nodes of the cell used for the verification; other nodes were not checked. `kubectl -n "$NAMESPACE" exec gpu-debug-core -- cat /proc/sys/kernel/yama/ptrace_scope` shows it for a node of yours |
| `kubectl debug --profile=restricted` (step 5) | A target that runs as a non-root UID that the ephemeral container runs as too: a pod-level `runAsUser` (`manifests/target-pod.yaml` sets 1000), or a target running as UID 1000, the image's `USER` | The profile sets `runAsNonRoot: true` on the ephemeral container. The pod-level `runAsUser` applies to the ephemeral container too and makes it run as the target's UID; without one, it runs as the image's `USER` 1000 and can attach only to a process of UID 1000. Only the target with a pod-level `runAsUser` was measured; a target that runs as root was not |
| LLDB attaching to a process of another UID (for example root), or of more capabilities | Not possible with this image and these steps | Linux ptrace access rules allow the attach only to a process of the same UID with no capability the debugger lacks. The ephemeral container runs as the Pod's `runAsUser` or as the image's `USER` 1000, and a capability added to a non-root container is not effective, because the runtime sets no ambient capabilities. Not measured |
| `kubectl debug --target=CONTAINER` | RBAC to `patch` `pods/ephemeralcontainers` in the namespace | The ephemeral container shares the target container's process namespace |
| Launching a program under LLDB with seccomp `RuntimeDefault` | `settings set target.disable-aslr false` before `run` | LLDB turns address randomization off with `personality()`, which the profile rejects: `personality set failed: Operation not permitted` |
| The GPU side of a process | LLDB runs in a container that has the GPU: the GPU Pod itself (`kubectl exec`), with LLDB in its image | The NVIDIA container toolkit mounts `/dev/nvidia*` and the driver's `libcudadebugger.so.1` only into the container that was allocated the GPU. An ephemeral container of this image gets neither (measured), so `kubectl debug` gives the CPU side only |
| The build Job | Seccomp and AppArmor `Unconfined` and `allowPrivilegeEscalation: true`, UID 1000, no privileged container, no service account token | Rootless BuildKit creates its own user namespace, with the setuid `newuidmap` and `newgidmap`. Pod Security `baseline` rejects the `Unconfined` profiles, so run the build in a namespace that does not enforce `baseline` |
| The build Job's `--oci-worker-no-process-sandbox` | Accepting that the build's `RUN` steps are not isolated from the BuildKit daemon's processes | The flag lets rootless BuildKit run without a privileged container: it does not mount a new `/proc` for each build step, so the steps do not get a process namespace of their own. BuildKit's [rootless documentation](https://github.com/moby/buildkit/blob/e4da654b1251f91e914fab18eba33743aefd7080/docs/rootless.md#about---oci-worker-no-process-sandbox) states that it "allows build executor containers to `kill` (and potentially `ptrace` depending on the seccomp configuration) an arbitrary process in the BuildKit daemon container". Here the `RUN` steps compile the fork's source, and the daemon holds the registry login. The documented alternative, `procMount: Unmasked`, unmasks `/proc` and is also rejected by Pod Security `baseline`; it was not tried. The miles example's Job does not use the flag: it runs BuildKit in a privileged container |
| The AWS CLI calls of step 2 | IAM: `ecr:DescribeRepositories`, `ecr:CreateRepository` (when the repository does not exist yet), `ecr:GetAuthorizationToken` and `ecr:DescribeImages` | `ecr:DescribeImages` looks up the digest that the build pushed, which steps 3 to 5 run |
| The registry login of the build | The ECR authorization token of the identity that runs `aws ecr get-login-password` | The token carries that identity's ECR permissions, for every repository it can reach in the account and Region, pull and push, for 12 hours; it is not limited to `ECR_REPOSITORY`. Step 2 uses it because it needs no IAM change in the cell, and deletes the Secret after the build. To narrow it, run the command as an identity that may only call `ecr:GetAuthorizationToken` and push to this one repository (`ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage` on its ARN); this example does not create such an identity |

The image sets no `NVIDIA_VISIBLE_DEVICES`, so a container of it that was not allocated a GPU sees none: no `/dev/nvidia*` in the reader Pod on a CPU node, nor in an ephemeral container added to a GPU Pod. Images that set `NVIDIA_VISIBLE_DEVICES=all` expose every GPU of the node, including GPUs allocated to other Pods, to such a container.

## Steps

The commands run from the root of a clone of this repository, in one shell. Set the values in the first block for your cell. `BUILD_NODEPOOL` and `GPU_NODEPOOL` are names of Karpenter NodePools in it. `NAMESPACE` must be a namespace for this example only: step 2 creates it unless it exists, and step 6 deletes it with everything in it, but only when it carries the label `app.kubernetes.io/name=gpu-debug` that step 2 gives it. An empty value stops `render` and every command that writes `${VAR:?}`, which includes the namespace checks of steps 2 and 6; the other `kubectl -n "$NAMESPACE"` lines do not check it and would use the default namespace of the `kubectl` context. Step 5 can be run again as it is (the verification run did so); it adds another ephemeral container each time, since ephemeral containers cannot be removed from a Pod. The other steps use `apply`, `--dry-run=client` and `--ignore-not-found` so that they can be repeated after the steps before them, but each was run once.

The outputs below are from one run of these steps from a fresh clone of this repository on 2026-12-21 (08:46 to 09:17 UTC), in GNU `bash` 5.2 with kubectl 1.37.4, with `NAMESPACE=gpu-debug-verify` and `ECR_REPOSITORY=gpu-debug-verify`, and nothing else changed in the first block. Lines that are left out are marked `...`.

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
CORE_DIR=$(mktemp -d)
: "${CORE_DIR:?}"
export CORE_DIR
render() { sed -e "s|__PUSH_IMAGE__|${IMAGE:?}|g" -e "s|__IMAGE__|${IMAGE_REF:-}|g" -e "s|__NAMESPACE__|${NAMESPACE:?}|g" -e "s|__BUILD_NODEPOOL__|${BUILD_NODEPOOL:?}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL:?}|g" "$1"; }
cd examples/tools/gpu-debug
```

### 2. Build the image in the cluster

The build took 23 to 25 minutes on a `g7.2xlarge` (8 vCPUs), most of it compiling LLVM, clang and LLDB, and used at most 14.1 GiB of ephemeral storage; the Job requests 20 GiB. The registry login reaches `kubectl` on standard input, never on a command line, as a Docker config in the Secret `gpu-debug-push`; it is valid for 12 hours, carries the ECR permissions of the identity that ran the command (see [Permissions](#permissions)), and is deleted after the build. The `for` loop checks the Job every 30 s, also after a failed `kubectl get`, and ends when it is `Complete` or `Failed`, or after 60 minutes; the Job's `activeDeadlineSeconds` fails the build itself after 60 minutes. The `kubectl wait --timeout=0s` lines succeed only for a `Complete` Job; for a failed or unfinished one they print `error: condition not met for jobs/gpu-debug-build`, return a non-zero status and do not print the build log, and `kubectl -n "$NAMESPACE" logs job/gpu-debug-build --tail=30` shows the reason. Only after a `Complete` Job does the step look up the digest that the build pushed under `IMAGE_TAG` and set `IMAGE_DIGEST` and `IMAGE_REF` (`REGISTRY/ECR_REPOSITORY@IMAGE_DIGEST`); steps 3 to 5 run the image by that digest, so they never run an older image that a node still holds under the same tag. Do not continue to step 3 unless the step printed `condition met` and the image reference: without them `IMAGE_REF` is empty, and the Pods of steps 3 to 5 are rejected (`spec.containers[0].image: Required value`).

```bash
aws ecr describe-repositories --region "$AWS_REGION" --repository-names "$ECR_REPOSITORY" >/dev/null 2>&1 || aws ecr create-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-scanning-configuration scanOnPush=true
kubectl get namespace "${NAMESPACE:?}" >/dev/null 2>&1 || render manifests/00-namespace.yaml | kubectl create -f -
kubectl -n "$NAMESPACE" create configmap gpu-debug-build-context --from-file=Dockerfile --from-file=src/ --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
ECR_TOKEN=$(aws ecr get-login-password --region "$AWS_REGION")
: "${ECR_TOKEN:?}" && printf '{"auths":{"%s":{"auth":"%s"}}}' "$REGISTRY" "$(printf 'AWS:%s' "$ECR_TOKEN" | base64 | tr -d '\n')" | kubectl -n "$NAMESPACE" create secret generic gpu-debug-push --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
unset ECR_TOKEN
unset IMAGE_DIGEST IMAGE_REF
kubectl -n "$NAMESPACE" delete job gpu-debug-build --ignore-not-found
render manifests/build-job.yaml | kubectl -n "$NAMESPACE" apply -f -
for i in {1..120}; do st=$(kubectl -n "$NAMESPACE" get job gpu-debug-build -o jsonpath='{.status.conditions[?(@.status=="True")].type}') || { sleep 30; continue; }; case " $st " in *" Complete "*|*" Failed "*) break ;; esac; sleep 30; done
kubectl -n "$NAMESPACE" delete secret gpu-debug-push
kubectl -n "$NAMESPACE" get job gpu-debug-build
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/gpu-debug-build --timeout=0s && kubectl -n "$NAMESPACE" logs job/gpu-debug-build | grep -E "lldb version|pushing manifest"
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/gpu-debug-build --timeout=0s >/dev/null && IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

`kubectl apply` prints a Pod Security warning for the build Job's `Unconfined` profiles (see [Permissions](#permissions)). The Job completes (`1/1`), and the last stage of the build ran `lldb --version` in the runtime image (the `grep` matches it twice, and the push line twice; the registry host is replaced by `...` here):

```text
...
secret "gpu-debug-push" deleted from gpu-debug-verify namespace
NAME              STATUS     COMPLETIONS   DURATION   AGE
gpu-debug-build   Complete   1/1           24m        24m
job.batch/gpu-debug-build condition met
#17 0.385 lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)
#17 0.605 lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)
#20 pushing manifest for .../gpu-debug-verify:lldb-ebc66f26-cuda13.2@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
#20 pushing manifest for .../gpu-debug-verify:lldb-ebc66f26-cuda13.2@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e 0.2s done
.../gpu-debug-verify@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
```

To use the image again later, in a new shell or after step 6 (the image stays in the repository while the Job does not), set the environment of step 1 and look up the digest without the Job:

```bash
IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

The tag can have been pushed again since; the digest it names now is the image that the Pods then run.

### 3. Produce a GPU core file and read it on the GPU node

The program aborts (exit code 134) after the driver has written the core file, about 11 MB. LLDB opens the core file as a GPU target: the warp of threads 64 to 95 stopped with `Warp MMU Fault`, and `errorPC` points at the store on line 12 of `src/illegal-address.cu`. The fault is reported for the whole warp and LLDB selects its first thread (64); selecting thread 78 (thread index 77) shows the bad pointer `q = 0x10`; the store of that thread goes to `q[77]`, address `0x144`. In batch mode LLDB may print the status of `thread select` late, after the line of the next command, as it does here (and does not in step 4). The line after the `wait` prints the image ID of the container and compares it with `IMAGE_REF` from step 2; steps 4 and 5 do the same for their containers.

```bash
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
id=$(kubectl -n "$NAMESPACE" get pod gpu-debug-core -o jsonpath='{.status.containerStatuses[0].imageID}') && echo "$id" && [ "$id" = "$IMAGE_REF" ] && echo "gpu-debug-core runs the image of step 2" || echo "gpu-debug-core does not run the image of step 2"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug
kubectl -n "$NAMESPACE" exec gpu-debug-core -- ls -l /cores
kubectl -n "$NAMESPACE" exec gpu-debug-core -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "thread backtrace" -o "frame variable" -o "register read PC errorPC" -o "disassemble -p -c 3" -o "thread select 78" -o "frame variable i q"
```

```text
pod/gpu-debug-core created
pod/gpu-debug-core condition met
.../gpu-debug-verify@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
gpu-debug-core runs the image of step 2
Starting GPU coredump generation, set the CUDA_COREDUMP_SHOW_PROGRESS environment variable to 1 to enable more detailed output
command terminated with exit code 134
total 11540
-rw-r--r--. 1 ubuntu ubuntu 11813868 Dec 21 09:11 illegal-address.nvcudmp
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f5b1f6f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) thread backtrace
* thread #65, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=64 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f5b1f6f3c10
  * frame #0: 0x00007f5b1f6f3c40 illegal-address.cubin`badStore(p=generic#0x00007f5b18200000, n=1024) at illegal-address.cu:13
(lldb) frame variable
(int *) p = generic#0x00007f5b18200000
(int) n = 1024
(int) i = 64
(int *) q = generic#0x00007f5b18200000
(lldb) register read PC errorPC
      PC = 0x00007f5b1f6f3c40 illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13  illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13
 errorPC = 0x00007f5b1f6f3c10 illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12  illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12
(lldb) disassemble -p -c 3
illegal-address.cubin`badStore:
->  0x7f5b1f6f3c40 <+1600>: ERRBAR 
    0x7f5b1f6f3c50 <+1616>: CGAERRBAR 
    0x7f5b1f6f3c60 <+1632>: EXIT   
(lldb) thread select 78
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
* thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f5b1f6f3c10
    frame #0: 0x00007f5b1f6f3c40 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
```

A workload of your own gets a core file of the same kind by setting the `CUDA_*` variables of [`manifests/core-gpu-pod.yaml`](manifests/core-gpu-pod.yaml) and writing to a volume that outlives the Pod. Only core files of 11 to 20 MB, from the small programs of the design note, were measured; size the volume for the GPU memory of the job's processes, which a core file can contain. That memory includes the job's model weights and the batches it was working on, so the core file is as sensitive as the job's data: anyone who can `exec` into the Pod or read the volume can read `/cores`, and the CPU core file of the aborting process goes to the node's crash handler (see [Known issues](#known-issues)), where anyone with access to the node can read it. For a core file of several GB, do not copy it through `kubectl cp` as step 4 does; mount the volume that holds it in the reader Pod instead. Build the code with `-G` for variables, or with `-lineinfo` for lines, registers and SASS without variables.

### 4. Read the core file on a node with no GPU

The core file is copied out of the GPU Pod through the machine that runs `kubectl`, and into a Pod that has no GPU. `kubectl cp` streams the file through the API server. During the verification, the stream out of the GPU Pod was reset in some of the copies (2 of 10 in a row in a [separate measurement](../../../docs/design-notes/lldb-gpu-debugging.md#measurements-with-the-examples-image)), and `kubectl cp` then exited with status 1 and left a shorter file (10,499,579 and 11,451,899 of 11,813,868 bytes); LLDB reads such a file with `warning: GPU corefile appears truncated`. The `for` loop repeats the copy until `kubectl cp` succeeds, at most 5 times, and the line after the copy into the reader Pod compares the SHA-256 of the file in both Pods; it also reports a failure when either `sha256sum` could not be run. In the run below, the first copy succeeded. The reader Pod landed on a `c7a.medium`, which has no `nvidia.com/gpu`, no `/dev/nvidia*` and no CUDA driver library, and LLDB reads the same threads, exception, line, variables and registers there.

```bash
for i in {1..5}; do kubectl -n "$NAMESPACE" cp gpu-debug-core:/cores/illegal-address.nvcudmp "$CORE_DIR/illegal-address.nvcudmp" && break; done
render manifests/core-reader-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core-reader --timeout=10m
id=$(kubectl -n "$NAMESPACE" get pod gpu-debug-core-reader -o jsonpath='{.status.containerStatuses[0].imageID}') && echo "$id" && [ "$id" = "$IMAGE_REF" ] && echo "gpu-debug-core-reader runs the image of step 2" || echo "gpu-debug-core-reader does not run the image of step 2"
kubectl get node "$(kubectl -n "$NAMESPACE" get pod gpu-debug-core-reader -o jsonpath='{.spec.nodeName}')" -o jsonpath='{.metadata.labels.node\.kubernetes\.io/instance-type} nvidia.com/gpu={.status.allocatable.nvidia\.com/gpu}{"\n"}'
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- bash -c 'ls /dev/nvidia* 2>&1 | head -n 1; ldconfig -p | grep -c -E "libcuda|libcudadebugger" || true'
kubectl -n "$NAMESPACE" cp "$CORE_DIR/illegal-address.nvcudmp" gpu-debug-core-reader:/cores/illegal-address.nvcudmp
a=$(kubectl -n "$NAMESPACE" exec gpu-debug-core -- sha256sum /cores/illegal-address.nvcudmp) && b=$(kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- sha256sum /cores/illegal-address.nvcudmp) && [ -n "$a" ] && [ "$a" = "$b" ] && echo "the same core file in both Pods" || echo "not verified or different: run the two cp lines again"
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "frame variable" -o "register read PC errorPC" -o "thread select 78" -o "frame variable i q"
```

```text
tar: Removing leading `/' from member names
pod/gpu-debug-core-reader created
pod/gpu-debug-core-reader condition met
.../gpu-debug-verify@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
gpu-debug-core-reader runs the image of step 2
c7a.medium nvidia.com/gpu=
ls: cannot access '/dev/nvidia*': No such file or directory
0
the same core file in both Pods
(lldb) target create --core /cores/illegal-address.nvcudmp
Core file '/cores/illegal-address.nvcudmp' (nvptx64) was loaded.
(lldb) thread list
Process 1 stopped
  224 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=* y=0 z=0)
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:13

* 32 thread(s): blockIdx(x=0 y=0 z=0) threadIdx(x=[64...95] y=0 z=0), stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f5b1f6f3c10
    illegal-address.cubin`badStore(int*, int) at illegal-address.cu:12
(lldb) frame variable
(int *) p = generic#0x00007f5b18200000
(int) n = 1024
(int) i = 64
(int *) q = generic#0x00007f5b18200000
(lldb) register read PC errorPC
      PC = 0x00007f5b1f6f3c40 illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13  illegal-address.cubin`badStore(int*, int) + 1600 at illegal-address.cu:13
 errorPC = 0x00007f5b1f6f3c10 illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12  illegal-address.cubin`badStore(int*, int) + 1552 at illegal-address.cu:12
(lldb) thread select 78
* thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7f5b1f6f3c10
    frame #0: 0x00007f5b1f6f3c40 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
(lldb) frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
```

### 5. Look at the CPU side of a running GPU process

`gpu-heartbeat` stands in for a stuck workload. `kubectl debug --profile=restricted` adds an ephemeral container with this image to its Pod, named `DEBUG_CONTAINER` (a new name each time the step runs), sharing the process namespace of the container `app` and running as the same UID with no capabilities; the first `for` loop waits up to 5 minutes for it to run, and the second prints the image of the target container and of the ephemeral container and compares it with `IMAGE_REF`. LLDB takes the executable through `/proc/PID/exe` and maps every file path to `/proc/PID/root/`, so that the target's own libraries (`libcuda.so.1` is mounted only into the target container) are found. Before that, the command refuses to attach when the target's environment sets `CUDA_MODULE_LOADING=EAGER` or `CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1`, the two variables of the processes that did not resume; it reads `/proc/PID/environ`, which holds the variables the process was started with, so a variable set by the program itself after its start is not seen. LLDB then attaches, prints the stacks of all threads and detaches without resuming in between. The process keeps running. LLDB stops it from the attach to the detach, for about 0.05 s, and 0.17 s once (three series of 5 timed attaches); in the second of the attach the launch rate dropped from 954 to 911 launches per second, and it came back. The stop time was measured separately, with the same commands and timestamps around the attach, in the design note's [measurements with the example's image](../../../docs/design-notes/lldb-gpu-debugging.md#measurements-with-the-examples-image).

```bash
kubectl -n "$NAMESPACE" delete pod gpu-debug-core gpu-debug-core-reader --ignore-not-found
render manifests/target-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-target --timeout=15m
DEBUG_CONTAINER=lldb-$(date +%s)
: "${DEBUG_CONTAINER:?}"
export DEBUG_CONTAINER
kubectl -n "$NAMESPACE" debug gpu-debug-target --target=app --profile=restricted --image="${IMAGE_REF:?}" --container="$DEBUG_CONTAINER" --attach=false -- sleep 3600
for i in {1..60}; do kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath="{.status.ephemeralContainerStatuses[?(@.name==\"$DEBUG_CONTAINER\")].state.running.startedAt}" | grep -q . && break; sleep 5; done
for c in app "$DEBUG_CONTAINER"; do id=$(kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath="{.status.containerStatuses[?(@.name==\"$c\")].imageID}{.status.ephemeralContainerStatuses[?(@.name==\"$c\")].imageID}") && echo "$c $id" && [ "$id" = "$IMAGE_REF" ] && echo "$c runs the image of step 2" || echo "$c does not run the image of step 2"; done
kubectl -n "$NAMESPACE" exec gpu-debug-target -c "$DEBUG_CONTAINER" -- bash -c 'pid=$(pgrep -x gpu-heartbeat); if tr "\0" "\n" < /proc/$pid/environ | grep -q -E "^(CUDA_MODULE_LOADING=EAGER|CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1)$"; then echo "started with CUDA_MODULE_LOADING=EAGER or CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1: not attaching"; exit 1; fi; lldb -b -o "target create /proc/$pid/exe" -o "target modules search-paths add / /proc/$pid/root/" -o "process attach -p $pid" -o "thread backtrace all" -o "detach"'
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
app .../gpu-debug-verify@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
app runs the image of step 2
lldb-1797844436 .../gpu-debug-verify@sha256:7659d490676718d8faf4d3aa6d4ff652c11ca6661ab3cec897dafc6f5f88d63e
lldb-1797844436 runs the image of step 2
(lldb) target create /proc/1/exe
Current executable set to '/proc/1/exe' (x86_64).
(lldb) target modules search-paths add / /proc/1/root/
(lldb) process attach -p 1
Process 1 stopped
* thread #1, name = 'gpu-heartbeat', stop reason = signal SIGSTOP
...
(lldb) thread backtrace all
* thread #1, name = 'gpu-heartbeat', stop reason = signal SIGSTOP
  * frame #0: 0x00007f506b8fdc1c [vdso]`___lldb_unnamed_symbol_bb0 + 108
    frame #1: 0x00007f506b52076d libc.so.6`clock_gettime + 29
    frame #2: 0x00007f5065d02684 libcuda.so.1`___lldb_unnamed_symbol_302660 + 36
...
    frame #9: 0x0000555da8b0ed05 gpu-heartbeat`cudaDeviceSynchronize + 405
    frame #10: 0x0000555da8aced73 gpu-heartbeat`main + 239
    frame #11: 0x00007f506b45e1ca libc.so.6`___lldb_unnamed_symbol_2a150 + 122
    frame #12: 0x00007f506b45e28b libc.so.6`__libc_start_main + 139
...
  thread #2, name = 'cuda00001400006', stop reason = signal SIGSTOP
    frame #0: 0x00007f506b54f3dd libc.so.6`__poll + 77
    frame #1: 0x00007f5065d038d7 libcuda.so.1`___lldb_unnamed_symbol_303790 + 327
...
(lldb) detach
Process 1 detached
t=13 launches_per_s=910.7
t=2 launches_per_s=953.9
t=25 launches_per_s=954.5
t=26 launches_per_s=954.5
```

Without the `search-paths` line, LLDB looks for `libcuda.so.1` in its own container, does not find it, and the frames inside the driver have no module. Do the same against a process of your own only when it was started without those two variables (see [Known issues](#known-issues)), and when it runs as the non-root UID that the ephemeral container gets (see [Permissions](#permissions)); Python processes show C frames only, so `py-spy dump --native` is the better first look for them.

### 6. Clean up

This deletes the namespace and everything in it, which is why `NAMESPACE` has to be a namespace for this example only. The first line deletes it only when it carries the label that step 2 gives it, and prints `not deleted: missing, or not created by this example` otherwise. That line is also printed when `kubectl get namespace` is not allowed or the delete fails; if the namespace exists, the example's objects are then still in it, and `gpu-debug-target` keeps a GPU node busy until they are deleted with `kubectl -n "${NAMESPACE:?}" delete pod/gpu-debug-core pod/gpu-debug-core-reader pod/gpu-debug-target job/gpu-debug-build configmap/gpu-debug-build-context secret/gpu-debug-push --ignore-not-found`.

```bash
owner=$(kubectl get namespace "${NAMESPACE:?}" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}') && [ "$owner" = gpu-debug ] && kubectl delete namespace "$NAMESPACE" || echo "not deleted: missing, or not created by this example"
rm -rf "$CORE_DIR"
```

The ECR repository and the image stay. Delete them with `aws ecr delete-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --force` when no longer needed.

## Debugging a small kernel interactively

Run a program that reproduces the problem under LLDB in a GPU Pod. Interactively, LLDB waits for a running GPU to stop before it reads the next command; in batch mode (`lldb -b`) it does not. The steps above use batch mode only where nothing has to wait for the GPU: core files, and the CPU side of a live process in step 5. `settings set target.disable-aslr false` is needed because the Pod's seccomp profile rejects the call with which LLDB turns address randomization off (see [Permissions](#permissions)). With the environment of step 1 set and `IMAGE_REF` from step 2 or from the block after it:

```bash
kubectl get namespace "${NAMESPACE:?}" >/dev/null 2>&1 || render manifests/00-namespace.yaml | kubectl create -f -
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
```

Then start LLDB:

```bash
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
* thread #65, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=64 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7fd54d6f4710
    frame #0: 0x00007fd54d6f4740 illegal-address.cubin`badStore(p=generic#0x00007fd546a00000, n=1024) at illegal-address.cu:13
target list
Current targets:
  target #0: /opt/gpu-debug/bin/illegal-address-debug ( arch=x86_64-unknown-linux-gnu, platform=host, pid=74, state=stopped )
* target #1: NVIDIA GPU Session ( arch=nvptx64-nvidia-cuda, platform=nvgpu, pid=1, state=stopped )
(lldb) thread select 78
(lldb) * thread #78, name = 'blockIdx(x=0 y=0 z=0) threadIdx(x=77 y=0 z=0)', stop reason = CUDA Exception(30): Warp MMU Fault at 0x7fd54d6f4710
    frame #0: 0x00007fd54d6f4740 illegal-address.cubin`badStore(p=generic#0x0000000000000010, n=1024) at illegal-address.cu:13
frame variable i q
(int) i = 77
(int *) q = generic#0x0000000000000010
(lldb) kill
Process 1 detached
(lldb) quit
Quitting LLDB will kill one or more processes. Do you really want to proceed: [Y/n]
```

The commands after `run` were typed at the prompt. LLDB prints its prompt before the GPU target reports the stop, so the stop and some of the typed commands appear after `(lldb)` on the same line. `kill` with the GPU target selected ends the GPU session (`Process 1 detached`); `quit` then asks before it kills the CPU process, and `Y` ends LLDB. Delete the namespace afterwards, with the same check as step 6:

```bash
owner=$(kubectl get namespace "${NAMESPACE:?}" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}') && [ "$owner" = gpu-debug ] && kubectl delete namespace "$NAMESPACE" || echo "not deleted: missing, or not created by this example"
```

With the core dump variables of the Pod set, the driver turns core dumps off for a program under a debugger (`CUDA coredump is not supported with other CUDA debugging tools`). A breakpoint by kernel name, set before `run`, stops all threads of the kernel at its first line (in the same run, a second session with `breakpoint set -n badStore` before `run`, then `thread list`: `1024 thread(s): blockIdx(x=[0...3] y=0 z=0) threadIdx(x=[0...255] y=0 z=0), stop reason = breakpoint 1.1`, at `illegal-address.cu:8`). `target select 0` and `target select 1` switch between the CPU and the GPU target; `thread info -j` shows the SM, warp and lane of the selected GPU thread; `memory read -p shared ADDRESS` reads shared memory, with `global`, `local` and `generic` as the other spaces.

This image has no Triton, and its steps do not debug a Triton kernel. What the fork's LLDB showed for Triton 3.6 kernels in another image is in the design note's [Triton row](../../../docs/design-notes/lldb-gpu-debugging.md#what-the-debugger-sees-on-sm_120).

## Known issues

Measured with the pinned commit on sm_120 and driver 595.91.07; the numbers and the runs behind them are in the [design note](../../../docs/design-notes/lldb-gpu-debugging.md). Items marked #49 are tracked in [#49](https://github.com/littlemex/distai-platform/issues/49).

| Issue | What happens | What to do |
| --- | --- | --- |
| An `EAGER` process may not resume after a detach (#49) | See the paragraph at the top of this README; the processes were started with both `CUDA_MODULE_LOADING=EAGER` and `CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION=1`, not separated. The three RL processes that blocked waited inside `libcudadebugger.so.1`: the two of the two-node runs in `cudaGetDevice`, after the driver had loaded the library into them at the detach, and the trainer of the 20 stop-and-continue cycles in `cudaStreamSynchronize`. The SGLang scheduler never timed out (7 minutes); the trainer rank was caught by the NCCL watchdog after 600 s, got `SIGABRT` 60 s later, while Ray still showed the job `RUNNING` 3 minutes after that. On the small programs that did not resume, the GPU target was not created within 181 s; `cuda-gdb` attached to the same 0.02 ms program and detached without hanging it ([command](https://github.com/littlemex/distai-platform/blob/69a9808fdd2339e20a8600ddfc4c5787e73c23be/measurements/81-lldb/README.md?plain=1#L42), [output](https://github.com/littlemex/distai-platform/blob/69a9808fdd2339e20a8600ddfc4c5787e73c23be/measurements/81-lldb/small-programs/raw/03e_cudagdb_100.prog.log)) | Do not attach LLDB to an `EAGER` process you need to keep. Use core files for the GPU side |
| The GPU side of a process started the default way is not visible | The driver refuses it: `Late attaching of a debugger that does not support CUDA lazy loading is not supported.` The CPU side attaches and the process continues after the detach. It is stopped from the attach to the detach: about 0.05 s, and 0.17 s once, for `gpu-heartbeat` (three series of 5 timed attaches, design note), 2.9 s for a SGLang scheduler and 3.0 s for a Megatron trainer rank 0 | Expected: this is how step 5 stays safe. Size the stop against the job's own timeouts |
| `CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0` hides the failure | With GPU core dumps on and this variable at 0, the driver writes the GPU core file and the program then continues: `cudaDeviceSynchronize` returns `no error` and `illegal-address-debug` exits 0 (without any core dump variable it returns `an illegal memory access was encountered` and exits 1) | Leave it unset, as `manifests/core-gpu-pod.yaml` does: the process aborts after the GPU core file is written |
| The CPU core file leaves the Pod | With the CPU core dump left on, the kernel hands the CPU core of the aborting process to the node's `kernel.core_pattern`, which on the EKS Amazon Linux 2023 GPU node is `\|/usr/lib/systemd/systemd-coredump ...`, a program on the node. `ulimit -c 0` in the container did not stop the kernel from reporting `core dumped` | Treat the node's crash handling as part of the node; this example does not change it |
| Using LLDB from this image in another image | Not verified: copying `/opt/lldb` and `nvdisasm` into the image of a workload was not built or run | - |
| Every GPU of the process stops | Stopping one GPU of a process stops its other GPUs. Another process on another GPU of the node is not stopped | - |
| Stopping a GPU takes time | 1.7 s for 16,384 GPU threads, 25-49 s for 125,952 | Keep reproducing kernels small |
| `lldb -b` does not wait for the GPU in a live session | In batch mode the next command runs before a running GPU has stopped (`Process is running`) | Use batch mode for core files and for the CPU side of a process (step 5); debug live GPU kernels interactively |
| Exceptions are not reported to the program under LLDB (#49) | After a device exception and `continue`, `cudaDeviceSynchronize` returns success | Do not rely on the program's own error handling while it runs under LLDB |
| A deleted breakpoint stops the GPU again (#49) | After `breakpoint delete -f`, the GPU stopped again for the deleted breakpoint (seen 4 times) | `continue` again, or restart the program |
| Variables | Shown for `-G` builds only; `-lineinfo` gives lines, registers and SASS | Build the reproducer with `-G` |
| Python frames | LLDB shows `_PyEval_EvalFrameDefault`, not Python function names or lines | `py-spy dump --native` |
| Instruction stepping | 7 stepping test methods of the fork's own suite fail on sm_120 (a step during another warp's exception, `stepi` over `WARPSYNC`, `next` on a divergent branch) | Prefer breakpoints to stepping |
| `kubectl debug` and the GPU side | An ephemeral container of this image has no GPU device and no driver library, so LLDB in it sees the CPU side only. In the experiments an ephemeral container did reach the GPU side, because its image set `NVIDIA_VISIBLE_DEVICES=all` (which exposes every GPU of the node), and only after `target create /proc/PID/root/PATH` before `process attach` | Debug the GPU side from inside the GPU container, and only for `EAGER` processes you can lose (first row) |
| CUDA major version | The build reads core files and attaches to drivers of CUDA 13.x only, as the fork documents | Rebuild against the headers of another major release |

## Re-pinning

The fork is pinned in one place, the `LLVM_FORK_REPO` and `LLVM_FORK_COMMIT` build arguments of the `Dockerfile` (`LLVM_FORK_COMMIT` is declared with its value once, before the first `FROM`, and used by both stages). To move to a newer commit of the fork, or to an LLVM release once the NVIDIA backend is in one: change those two arguments, change the commit in this README and in the design note, change `IMAGE_TAG` in step 1 to `lldb-` followed by the first 8 characters of the new commit (`tests/0.static.sh` fails while any of these disagree), rebuild, and run steps 3 to 5 again. Check the CMake variables against the new commit's `lldb/docs/use/nvgpu-support.rst` (for the pinned commit: [`nvgpu-support.rst`](https://github.com/clayborg/llvm-project/blob/ebc66f262920ab78385b12fb42be1c9e37a57dfb/lldb/docs/use/nvgpu-support.rst)).

The build fetches the pinned commit by its SHA from the fork. If the `meta-nvidia` branch is rebased or force-pushed so that no branch or tag of the fork contains the commit any more, GitHub may stop serving it and the build's `git fetch` fails. Then re-pin to a commit the fork still contains, or push the commit to a repository you control and set `LLVM_FORK_REPO` to it.

The base images are pinned by digest, but the Ubuntu packages that both stages install with `apt-get` are not pinned to versions: a rebuild installs the versions the Ubuntu 24.04 archive has on that day. The runtime stage's `ldd`, `lldb --version` and `import lldb` checks fail the build when a package change breaks LLDB's start, not when it changes LLDB's behavior.
