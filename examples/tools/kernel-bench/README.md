# kernel-bench (issue #167)

A harness that measures, tunes and profiles a single GPU kernel on this platform, and compares implementations of the same operation (GEMM and attention) written in different languages: the vendor libraries (cuBLAS, cuDNN), Triton, TLX (the Triton extension of [`facebookexperimental/triton`](https://github.com/facebookexperimental/triton)), and FlashAttention 4 (CuTe DSL). It has three modes behind one CLI, `bench`, `tune` and `profile`, which all write the same result record, and a `compare` mode that reads the records.

On Blackwell, a harness that times each implementation in its own process, with its own default inputs, gives answers that differ by 20 to 60 % from a careful one; the measurements behind this are in [#167](https://github.com/littlemex/distai-platform/issues/167). This harness therefore fixes four things that a naive harness leaves open: one input distribution for every implementation, recorded with the result; every implementation of a case in one process on one GPU, interleaved round by round; an accuracy result against a float64 reference next to every speed result; and the configuration each kernel ran with, and who chose it.

**This is an example, not part of the platform.** It lives under `examples/`, not `gitops/` (see [`../../../AGENTS.md`](../../../AGENTS.md) section 3): nothing in `infra/foundation/` or `gitops/` depends on it, and nothing here is delivered to a cell. Nothing runs until a user submits one of its Jobs.

**The record and the mode names are accelerator neutral; the backend is CUDA only.** Kernel timing, tuning and profiling on AWS Trainium and Inferentia use NKI and `neuron-profile`, which share nothing with the CUDA toolchain below the CLI. A Neuron backend would write the same record (see [Neuron](#neuron)); it is out of scope here.

## What it is for, and what it is not for

| Use it for | Not for |
| --- | --- |
| Whether a DSL kernel (Triton, TLX, CuTe DSL) is as fast as the vendor library on the GPU a capacity pool provides, for given shapes | Whole-workload throughput or latency; use [`examples/inference/_shared/`](../../inference/) (load-replay and scorer) |
| How much a kernel's speed depends on its configuration (`tune`), its input values (`--dist`) and the GPU it lands on (several replicas) | Ranking GPUs or instance types against each other: one GPU's absolute numbers vary from GPU to GPU (see [Known issues](#known-issues)) |
| A Nsight Systems report of one kernel, with the timed region marked, next to its record (`profile`) | Profiling an unmodified training or inference job; that is NVIDIA's `devtools-sidecar-injector`, see [#118](https://github.com/littlemex/distai-platform/issues/118) |
| Accuracy of a fast kernel against float64 | Deciding whether that accuracy is good enough for a model; the record gives numbers, not a verdict |

## How a measurement works

A **case** is one shape with one dtype, one memory layout and one input distribution. For each case, in one process on one GPU:

1. The inputs are drawn once from the distribution (`--dist`, default normal with mean 0 and standard deviation 1) and shared by every implementation.
2. Each implementation is called `--warmup` times (default 10). Compilation and autotuning happen here. When the very first call raises and the second succeeds, the first error is kept in the record (`warmup.first_call_error`).
3. The output of the first call is compared with a float64 reference computed on the GPU (`--accuracy fp64`, default).
4. The timed rounds (`--rounds`, default 15): every round times every implementation once, in an order that rotates by one position per round. Each measurement is CUDA events around back-to-back calls (`--launches`, by default as many as take `--target-ms`, 20 ms), divided by the number of calls.
5. One record per implementation: the median, 10th and 90th percentile of the per-round times, TFLOPS from the median, the accuracy, the configuration, and the per-round times.

A replica of the Job does the same on another GPU. `compare` divides each implementation's median by the baseline's median of the same GPU, and shows these ratios across GPUs.

## What is in this directory

| Path | What it is |
| --- | --- |
| `kernel_bench/` | The Python package. `cli.py` (modes), `runner.py` (bench and tune), `profile.py`, `compare.py`, `record.py` (the record and its check), `shapes.py` (shape tables, FLOP counts), `schedule.py` (round order), `stats.py`, `inputs.py` (distributions), `accuracy.py`, `timing.py`, `impls.py` (implementations), `triton_kernels.py` (the plain Triton GEMM), `envinfo.py` (GPU, driver, versions), `third_party.py` (loads the pinned third-party files after checking their SHA-256), `selfcheck.py` (image build check). `record`, `shapes`, `schedule`, `stats`, `compare` and `inputs.parse_distribution` need only the Python standard library |
| `Dockerfile` | Two stages on the digest-pinned CUDA 13.2 development image. `tlx-build` builds the TLX fork of Triton from source at the pinned commit. `runtime` installs Nsight Systems and Nsight Compute at pinned package versions, fetches the third-party files and checks their SHA-256, and creates one Python environment per toolchain from the hashed locks; `kernel_bench.selfcheck` fails the build if an environment is not the expected one |
| `requirements/upstream.in`, `requirements/upstream.lock` | Toolchain `upstream`: torch 2.16.0, triton 3.9.0, flash-attn-4 4.0.0b45, nvidia-cutlass-dsl 4.9.0 and their dependencies, every one pinned with hashes |
| `requirements/tlx.lock` | Toolchain `tlx`: `upstream.lock` without its `triton` entry; Triton comes from the fork |
| `requirements/tlx-build.in`, `requirements/tlx-build.lock` | The build-only environment of the fork (its own `python/requirements.txt`, pinned) |
| `third_party/sources.tsv` | Every third-party source: repository, commit, path, SHA-256 and file name. The TLX compiler and tutorials, and Triton tutorial 09 |
| `manifests/00-namespace.yaml` | The namespace; Pod Security `warn` and `audit` at `baseline` |
| `manifests/build-job.yaml` | Rootless BuildKit Job that builds the `Dockerfile` in the cluster and pushes it to Amazon ECR, as [`../gpu-debug/manifests/build-job.yaml`](../gpu-debug/manifests/build-job.yaml) does; the build context arrives as one tar file in a ConfigMap |
| `manifests/bench-job.yaml` | Indexed Job: `REPLICAS` Pods with one GPU each, each running `bench` or `tune` |
| `manifests/profile-job.yaml` | Job with one GPU running `profile`; it waits until the report has been copied out |
| `tests/0.static.sh` | Static checks: pinned images and requirements, the third-party pins and the TLX commit, manifests render, Pod Security fields, one GPU per Pod, Nsight Compute off by default, README sections and copy-pasteable command blocks, no environment-specific values. Needs `python3` with PyYAML, `shellcheck` and `npx`, and fails when one is missing |
| `tests/1.unit.sh`, `tests/unit/` | CPU-only unit tests (pytest through `uv`) of the record, the round order, the shape tables, the FLOP counts and the modules that must not import torch |

## Implementations

| Op | Name | What | Configuration recorded as | Runs on (declared, see [Known issues](#known-issues)) |
| --- | --- | --- | --- | --- |
| gemm | `cublas` | `torch.matmul` | `library`, with PyTorch's reduced-precision flags | every GPU |
| gemm | `triton` | A plain Triton kernel of this package: no TMA, no warp specialization, autotuned over block sizes | `autotune`, the chosen config | compute capability 8.0 and newer |
| gemm | `triton-09-tma-persistent`, `triton-09-tma-persistent-ws` | `matmul_tma_persistent` of Triton tutorial 09 at `v3.9.0`, without and with warp specialization; B stored as N x K only | `autotune` | 9.0 and newer |
| gemm | `tlx-heuristic` | TLX Blackwell GEMM tutorial with its built-in shape heuristic | `heuristic`, the config the heuristic returned | 10.x, toolchain `tlx` |
| gemm | `tlx-autotune` | The same kernel, autotuned over its config space | `autotune` | 10.x, toolchain `tlx` |
| attention | `sdpa-cudnn`, `sdpa-flash` | `torch.nn.functional.scaled_dot_product_attention` restricted to the cuDNN or the FlashAttention backend | `library` | 8.0 and newer |
| attention | `fa4` | FlashAttention 4, `flash_attn.cute.flash_attn_func` | `internal` | 9.x and 10.x |
| attention | `tlx` | TLX Blackwell attention tutorial (warp-specialized, pipelined, persistent) | `internal` | 10.x, toolchain `tlx` |

`python -m kernel_bench list` prints the shape tables and, on a GPU, whether each implementation is available there and why not. Without `--impl`, every available implementation runs; an implementation named in `--impl` that is not available gives a record whose `error` says why.

The shape tables (`--shapes`): `paper` is Table 3 (GEMM, GB1 to GB16) and Table 6 (attention, AFC/AFN/ABC 1 to 5) of the TLX paper, [arXiv:2605.10905](https://arxiv.org/abs/2605.10905); `extra` are shapes outside those tables (a sequence length that is not a power of two, head dimension 64, M and N that are not a multiple of 128); `smoke` are small shapes for any GPU. Rows of the paper's attention table carry their own phase and mask; every other attention row takes `--phase` and `--mask`. Explicit shapes are `MxNxK` and `BxHxSxD`.

## Prerequisites

- A cell built with [`infra/foundation/`](../../../infra/foundation/README.md) and [`gitops/`](../../../gitops/README.md), and `kubectl` pointing at it.
- A Karpenter NodePool with NVIDIA GPUs and the NVIDIA device plugin, with a CUDA driver that supports CUDA 13.2 (driver 595 or newer), whose nodes carry the taint `nvidia.com/gpu:NoSchedule`, for example the light-tier pool of [`gitops/cells/dp-a19-gpu-r3/capacity-pool/gpu.yaml`](../../../gitops/cells/dp-a19-gpu-r3/capacity-pool/gpu.yaml) (`g7`, `g6e`, `g5`). The `tlx` implementations need a Blackwell data-center GPU (compute capability 10.x, for example `p6-b200`), which is usually a Capacity Block. The image is large (two PyTorch environments with their CUDA libraries on the CUDA development image; its size is not measured yet), so the GPU nodes need a root volume well above the 20 GiB default; the pool above sets `rootVolumeSizeGi: "100Gi"`.
- A NodePool for the build whose nodes have at least 8 vCPUs, 32 GiB of memory and 120 GiB of ephemeral storage. The build requests no GPU, but tolerates the GPU taint so that `BUILD_NODEPOOL` can be a GPU NodePool when no CPU NodePool has nodes this large.
- Outbound HTTPS from the build Pod to GitHub (the fork and the third-party files), PyPI, the LLVM and NVIDIA tool downloads of the fork's `setup.py`, and the CUDA apt repository.
- Permission to create an ECR repository and push to it, from the machine that runs the commands (`aws ecr get-login-password`).
- `aws`, `kubectl`, `sed`, `tar`, `base64`, `tr`, `bash`, and `python3` 3.9 or newer for `compare` (standard library only).

## Permissions

| What | Needs | Why |
| --- | --- | --- |
| Creating and deleting the namespace (steps 2 and 7) | Cluster-scoped RBAC: `get`, `create` and `delete` on `namespaces`. Without them, an administrator applies `manifests/00-namespace.yaml` and later deletes the namespace | Namespaces are not namespaced |
| Everything else in the steps | Namespace-scoped RBAC in `NAMESPACE`: `get`, `list`, `watch`, `create`, `patch` and `delete` on `configmaps`, `secrets`, `jobs` and `pods`; `get` on `pods/log`; `create` on `pods/exec` (also used by `kubectl cp`) | Derived from the commands of steps 2 to 6 |
| The bench and profile Pods | A namespace that allows Pod Security `restricted`: UID 1000, no capabilities, no privilege escalation, seccomp `RuntimeDefault`, no service account token | Timing and Nsight Systems' CUDA and NVTX tracing need nothing more. Nsight Systems runs with CPU sampling and context-switch tracing off (`--sample=none --cpuctxsw=none`), which would need the node's `perf_event` settings |
| Nsight Compute (`--profiler ncu`, off by default) | The node's NVIDIA driver must allow GPU performance counters for users that are not administrators: the kernel module parameter `NVreg_RestrictProfilingToAdminUsers=0`, which `/proc/driver/nvidia/params` shows as `RmProfilingAdminOnly: 0` | With the driver's default (`RmProfilingAdminOnly: 1`), `ncu` fails with `ERR_NVGPUCTRPERM`. The profile mode reads `/proc/driver/nvidia/params` and refuses with an error record before it starts `ncu`. The parameter is set when the driver loads, on the node (its AMI or user data); this example does not change nodes, and the alternative of giving the Pod `CAP_SYS_ADMIN` is not offered because it does not meet `restricted`. `kubectl -n "$NAMESPACE" exec POD -- grep RmProfilingAdminOnly /proc/driver/nvidia/params` shows the value on a node |
| The build Job | Seccomp and AppArmor `Unconfined` and `allowPrivilegeEscalation: true`, UID 1000, no privileged container, no service account token | Rootless BuildKit, as in [`../gpu-debug/README.md`](../gpu-debug/README.md#permissions); Pod Security `baseline` rejects the `Unconfined` profiles, so run the build in a namespace that does not enforce `baseline` |
| The build Job's `--oci-worker-no-process-sandbox` | Accepting that the build's `RUN` steps are not isolated from the BuildKit daemon's processes, which hold the registry login | The same trade-off as gpu-debug's build, described in its [Permissions](../gpu-debug/README.md#permissions) table. Here the `RUN` steps compile the TLX fork and run its `setup.py`, which downloads its pinned LLVM build |
| The AWS CLI calls of step 2 | IAM: `ecr:DescribeRepositories`, `ecr:CreateRepository` (when the repository does not exist yet), `ecr:GetAuthorizationToken` and `ecr:DescribeImages` | `ecr:DescribeImages` looks up the digest that the build pushed |
| The registry login of the build | The ECR authorization token of the identity that runs `aws ecr get-login-password` | The token carries that identity's ECR permissions for 12 hours; step 2 deletes the Secret after the build. See gpu-debug's [Permissions](../gpu-debug/README.md#permissions) for how to narrow it |

Records and reports contain the node name and the GPU UUID of the GPU that measured them. Remove both before pasting a record where others can read it.

## Steps

The commands run from the root of a clone of this repository, in one shell. Set the values in the first block for your cell. `BUILD_NODEPOOL` and `GPU_NODEPOOL` are names of Karpenter NodePools. `NAMESPACE` must be a namespace for this example only: step 2 creates it unless it exists, and step 7 deletes it with everything in it, but only when it carries the label `app.kubernetes.io/name=kernel-bench` that step 2 gives it. `ARGS` must not contain `|`, which the `render` function uses as its separator.

### 1. Set the environment

```bash
export AWS_REGION=us-west-2
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
: "${AWS_ACCOUNT_ID:?}"
export AWS_ACCOUNT_ID
export NAMESPACE=kernel-bench
export BUILD_NODEPOOL=gpu
export GPU_NODEPOOL=gpu
export ECR_REPOSITORY=kernel-bench
export IMAGE_TAG=kb-778f87cc-cuda13.2
export REGISTRY=${AWS_ACCOUNT_ID:?}.dkr.ecr.${AWS_REGION:?}.amazonaws.com
export IMAGE=${REGISTRY:?}/${ECR_REPOSITORY:?}:${IMAGE_TAG:?}
export HOLD_SECONDS=1800
RESULTS_DIR=$(mktemp -d)
: "${RESULTS_DIR:?}"
export RESULTS_DIR
render() { sed -e "s|__PUSH_IMAGE__|${IMAGE:?}|g" -e "s|__IMAGE__|${IMAGE_REF:-}|g" -e "s|__NAMESPACE__|${NAMESPACE:?}|g" -e "s|__BUILD_NODEPOOL__|${BUILD_NODEPOOL:?}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL:?}|g" -e "s|__REPLICAS__|${REPLICAS:-1}|g" -e "s|__TOOLCHAIN__|${TOOLCHAIN:-upstream}|g" -e "s|__MODE__|${MODE:-bench}|g" -e "s|__RUN_ID__|${RUN_ID:-}|g" -e "s|__ARGS__|${ARGS:-}|g" -e "s|__HOLD_SECONDS__|${HOLD_SECONDS:?}|g" "$1"; }
wait_job() { for i in {1..360}; do st=$(kubectl -n "$NAMESPACE" get job "$1" -o jsonpath='{.status.conditions[?(@.status=="True")].type}') || { sleep 30; continue; }; case " $st " in *" Complete "*|*" Failed "*) break ;; esac; sleep 30; done; kubectl -n "$NAMESPACE" get job "$1"; }
cd examples/tools/kernel-bench
```

`wait_job` checks a Job every 30 s and returns when it is `Complete` or `Failed`, or after 3 hours.

### 2. Build the image in the cluster

The build context (the `Dockerfile`, `requirements/`, `third_party/` and `kernel_bench/`) goes into the ConfigMap `kernel-bench-build-context` as one gzipped tar file (`COPYFILE_DISABLE=1` keeps macOS `tar` from adding `._` files). The registry login reaches `kubectl` on standard input, as in gpu-debug, and is deleted after the build. Only after a `Complete` Job does the step look up the digest that the build pushed and set `IMAGE_REF`; the later steps run the image by that digest. Do not continue unless the step printed `condition met` and the image reference.

```bash
aws ecr describe-repositories --region "$AWS_REGION" --repository-names "$ECR_REPOSITORY" >/dev/null 2>&1 || aws ecr create-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-scanning-configuration scanOnPush=true
kubectl get namespace "${NAMESPACE:?}" >/dev/null 2>&1 || render manifests/00-namespace.yaml | kubectl create -f -
COPYFILE_DISABLE=1 tar --exclude=__pycache__ -czf - Dockerfile requirements third_party kernel_bench | kubectl -n "$NAMESPACE" create configmap kernel-bench-build-context --from-file=context.tar.gz=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
ECR_TOKEN=$(aws ecr get-login-password --region "$AWS_REGION")
: "${ECR_TOKEN:?}" && printf '{"auths":{"%s":{"auth":"%s"}}}' "$REGISTRY" "$(printf 'AWS:%s' "$ECR_TOKEN" | base64 | tr -d '\n')" | kubectl -n "$NAMESPACE" create secret generic kernel-bench-push --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -
unset ECR_TOKEN
unset IMAGE_DIGEST IMAGE_REF
kubectl -n "$NAMESPACE" delete job kernel-bench-build --ignore-not-found
render manifests/build-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-build
kubectl -n "$NAMESPACE" delete secret kernel-bench-push
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/kernel-bench-build --timeout=0s && kubectl -n "$NAMESPACE" logs job/kernel-bench-build -c buildkit | grep -E "^#[0-9]+ .*(ok: |FAIL: |pushing manifest)"
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/kernel-bench-build --timeout=0s >/dev/null && IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

The `grep` shows the lines of `kernel_bench.selfcheck` for both environments (every line starts with `ok:`; a `FAIL:` line fails the build) and the push. For a failed build, `kubectl -n "$NAMESPACE" logs job/kernel-bench-build -c buildkit --tail=50` shows the reason.

To use the image again later, set the environment of step 1 and look up the digest without the Job:

```bash
IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

### 3. Compare implementations on two GPUs of the light tier

Two replicas, each on one GPU, run the cuBLAS and plain Triton GEMMs on the small shapes, with three input distributions, and then the SDPA backends on the small attention shapes. The records are the lines of the container logs that start with `{"record": "kernel-bench/v1"`; `compare` picks them out of the saved logs. The Job's exit status is 1 when any record has an error, so a `Failed` Job still has records; `compare` lists the errors.

```bash
export TOOLCHAIN=upstream MODE=bench REPLICAS=2
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-light-gemm
export ARGS="--op gemm --impl cublas,triton --shapes smoke,GX1 --dist normal --dist int:-8,8 --dist zeros"
kubectl -n "$NAMESPACE" delete job kernel-bench-run --ignore-not-found
render manifests/bench-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-run
kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name=kernel-bench-run --tail=-1 --max-log-requests=16 > "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-light-attention
export ARGS="--op attention --impl sdpa-cudnn,sdpa-flash --shapes smoke --phase fwd"
kubectl -n "$NAMESPACE" delete job kernel-bench-run --ignore-not-found
render manifests/bench-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-run
kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name=kernel-bench-run --tail=-1 --max-log-requests=16 > "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

`compare` prints one row per case and implementation. The rows of one shape with the three distributions show how much the input values change the time; the `x base` column shows the per-GPU ratio to the baseline (`cublas` for GEMM, `sdpa-cudnn` for attention) as smallest/median/largest over the GPUs, and `GPU spread` how far the implementation's own median differs between the GPUs.

### 4. Compare TLX, Triton, FlashAttention 4 and the libraries on a B200

The same, with the `tlx` toolchain on a NodePool of `p6-b200` nodes (set `GPU_NODEPOOL` to it) and four replicas. `tlx-autotune` autotunes every shape during its warm-up, which makes this run much longer than the others.

```bash
export TOOLCHAIN=tlx MODE=bench REPLICAS=4
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-gemm
export ARGS="--op gemm --impl cublas,triton-09-tma-persistent-ws,tlx-heuristic,tlx-autotune --shapes paper,extra"
kubectl -n "$NAMESPACE" delete job kernel-bench-run --ignore-not-found
render manifests/bench-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-run
kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name=kernel-bench-run --tail=-1 --max-log-requests=16 > "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-attention
export ARGS="--op attention --impl sdpa-cudnn,fa4,tlx --shapes paper,extra --phase fwd"
kubectl -n "$NAMESPACE" delete job kernel-bench-run --ignore-not-found
render manifests/bench-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-run
kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name=kernel-bench-run --tail=-1 --max-log-requests=16 > "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

The attention rows also carry `mean abs err` (the larger of the outputs' mean absolute errors against float64); each record also has `accuracy.outputs.NAME.ref_rounding`, the error of the float64 answer rounded to bf16, which is the floor for that number.

### 5. Run an autotuner and record its choice

`tune` runs only implementations that have an autotuner, and records, next to the timing of the chosen configuration, every candidate the autotuner measured (`config.candidates`, fastest first, each with Triton's `[median, p20, p80]` in ms). Here: the autotuners of the TLX GEMM and of tutorial 09 on GB6 and on GX3, a shape of the same category that is not in the paper's table. The heuristic configuration of the TLX GEMM is not tunable and runs in `bench` as `tlx-heuristic` (step 4).

```bash
export TOOLCHAIN=tlx MODE=tune REPLICAS=1
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-tune
export ARGS="--op gemm --impl tlx-autotune,triton-09-tma-persistent-ws --shapes GB6,GX3"
kubectl -n "$NAMESPACE" delete job kernel-bench-run --ignore-not-found
render manifests/bench-job.yaml | kubectl -n "$NAMESPACE" apply -f -
wait_job kernel-bench-run
kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name=kernel-bench-run --tail=-1 --max-log-requests=16 > "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

### 6. Profile one case with Nsight Systems

The profile Job runs one implementation on one shape under `nsys` and writes `RUN_ID-IMPL-SHAPE.nsys-rep` and `RUN_ID.jsonl` to `/results`. The records' `profile` block names the report and its SHA-256. The Pod then waits up to `HOLD_SECONDS` (holding the GPU) until the report has been copied out; the last command lets it finish.

```bash
export TOOLCHAIN=upstream
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-profile
export ARGS="--op gemm --impl cublas --shapes GX1"
kubectl -n "$NAMESPACE" delete job kernel-bench-profile --ignore-not-found
render manifests/profile-job.yaml | kubectl -n "$NAMESPACE" apply -f -
for i in {1..60}; do POD=$(kubectl -n "$NAMESPACE" get pod -l batch.kubernetes.io/job-name=kernel-bench-profile -o jsonpath='{.items[0].metadata.name}' 2>/dev/null) && [ -n "$POD" ] && break; sleep 5; done
: "${POD:?}"
kubectl -n "$NAMESPACE" wait --for=condition=Ready "pod/$POD" --timeout=30m
for i in {1..240}; do kubectl -n "$NAMESPACE" logs "$POD" 2>/dev/null | grep -q "waiting for /results/.collected" && break; sleep 15; done
kubectl -n "$NAMESPACE" logs "$POD" | grep "profile exited with status"
kubectl -n "$NAMESPACE" cp "$POD:/results" "$RESULTS_DIR/$RUN_ID"
ls -l "$RESULTS_DIR/$RUN_ID"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID/$RUN_ID.jsonl"
kubectl -n "$NAMESPACE" exec "$POD" -- touch /results/.collected
```

Open the `.nsys-rep` file with Nsight Systems; the timed rounds are the NVTX ranges `kernel_bench/IMPL/roundN`, and nothing before them (compilation, autotuning, the accuracy check) is captured. For Nsight Compute, add `--profiler ncu` to `ARGS` on a node that allows GPU performance counters (see [Permissions](#permissions)); it runs one round of one launch and profiles the first 10 kernels of the timed region (`--ncu-launch-count`, `--ncu-set`). On a node that does not, the Job fails and its record's `error` says why.

### 7. Clean up

This deletes the namespace and everything in it, only when it carries the label that step 2 gives it.

```bash
owner=$(kubectl get namespace "${NAMESPACE:?}" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}') && [ "$owner" = kernel-bench ] && kubectl delete namespace "$NAMESPACE" || echo "not deleted: missing, or not created by this example"
rm -rf "$RESULTS_DIR"
```

The ECR repository and the image stay. Delete them with `aws ecr delete-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --force` when no longer needed.

## Reading a record

One JSON object per line, one per (implementation, case); `kernel_bench/record.py` defines and checks it.

| Field | What it holds |
| --- | --- |
| `record` | `kernel-bench/v1`, always the first key |
| `run_id`, `mode`, `replica`, `time_utc` | The run (shared by the replicas of a Job), `bench`/`tune`/`profile`, the Job's completion index, the time of the record |
| `accelerator` | `type` (`nvidia-gpu`), `name`, `uuid`, `compute_capability`, `multiprocessor_count`, `memory_bytes`, `driver`, power limit, maximum SM clock, temperature and performance state at the start, `node` |
| `toolchain` | `name` (`upstream` or `tlx`), Python, the versions of torch, triton, flash-attn-4, the CuTe DSL, cuDNN and the CUDA libraries, and `triton_distributions`: every installed distribution providing `triton` (more than one is the collision of [Known issues](#known-issues)) |
| `impl`, `impl_source` | The implementation; for third-party code, the repository, commit, path and SHA-256 of the file that ran |
| `op`, `shape` | `gemm` or `attention`; the shape ID, its table, its dimensions, and for attention the phase and `causal` |
| `dtype`, `layout` | `bf16` or `fp16`; the stored shapes and strides of the inputs (for example `b.stored: NK`) |
| `input` | The distribution, its parameters and the seed |
| `config` | `source`: `library` (chosen inside cuBLAS or cuDNN), `internal` (the implementation's own dispatch), `heuristic` (a shape rule, no measurement) or `autotune`; `values`: the configuration that ran, when visible; `candidates` in `tune` mode |
| `timing` | `method` (`events` or `do_bench`), `rounds`, `launches_per_round`, `warmup_calls`, the L2 state, `ms_rounds` (every round) |
| `ms_median`, `ms_p10`, `ms_p90` | Over the rounds, linear interpolation between ranks |
| `flops`, `tflops`, `flops_convention` | GEMM `2*M*N*K`; attention `4*B*H*S_q*S_kv*D`, halved when causal, times 2.5 for the backward pass |
| `accuracy` | The reference, and per output (`c`, `o`, or `dq`/`dk`/`dv`): `max_abs`, `mean_abs`, `nonfinite`, `ref_abs_max` and `ref_rounding` |
| `warmup` | Number of warm-up calls and `first_call_error` |
| `profile` | In `profile` mode: the profiler, its version, the report file, its SHA-256 and size, the command and its exit status |
| `error` | Null, or why this implementation has no timing for this case; a record with an error has no timing |

`--timer do_bench` uses `triton.testing.do_bench` (median, L2 cleared before every call) inside the same interleaved rounds, as a cross-check. Its numbers measure cold-L2 calls and are not comparable with `events` numbers; `compare` keeps the two apart.

## Known issues

| Issue | What happens | What to do |
| --- | --- | --- |
| Not yet verified on a cluster | The image has not been built and the steps have not been run; the build's duration, the image size, the build Job's storage and the bench Jobs' memory requests are not measured. The Nsight package paths in the `Dockerfile` and the `tar` of the BuildKit image used by the build's init container are checked only by the build itself | The build fails at the first wrong assumption (`selfcheck`, `--version` of `nsys` and `ncu`, `sha256sum -c`, `pip check`) |
| The values of the inputs change the speed of a GEMM | On a B200, cuBLAS fp16 8192 x 8192 x 16384 reached 1351 TFLOPS with normal(0,1) inputs, 1692 with integers in [-8, 8] and 2162 with zeros ([#167](https://github.com/littlemex/distai-platform/issues/167)). Other benchmarks use other defaults: CUTLASS example 70 small integers, the CuTe DSL GEMM example uniform values | Compare only records with the same `input`; `compare` never mixes them. The default, normal(0,1), is the same for every implementation |
| GPUs of the same node disagree | Two B200 GPUs of one node differed by up to 40 % on small or skinny shapes (`589824 x 256 x 128`, `2048 x 64512 x 256`), within 3 % on large squares | Read the per-GPU ratio (`x base`), not one GPU's absolute number, and run several replicas |
| A kernel's speed depends on the configuration chosen for it | The TLX GEMM on `442368 x 448 x 192` reached 419 TFLOPS with its heuristic config and 671 autotuned (cuBLAS 499) | `tlx-heuristic` and `tlx-autotune` are separate implementations, and every record says who chose its config |
| A faster kernel can be less accurate | TLX attention forward (B=4, H=48, S=2048, D=128, bf16) had a mean absolute error of 1.49e-4 against float64, FlashAttention 4 and cuDNN 6.57e-5, while TLX was 14-23 % faster than FlashAttention 4 there | Read `accuracy` with every speed number |
| The TLX attention tutorial special-cases benchmark shapes | Its entry point takes other code paths for exact shapes ([`paper_shape`, `certified_tb_shape`](https://github.com/facebookexperimental/triton/blob/778f87ccfcab15a452b3822e9137a44a85ec79b1/third_party/tlx/tutorials/blackwell_fa_ws_pipelined_persistent.py#L5774-L5790)) that depend on the layout of the inputs | The `extra` table has shapes outside the paper's tables, and the record carries the layout; compare both |
| `pip install flash-attn-4` replaces the TLX Triton | Installing flash-attn-4 next to `fbtriton` 3.7.4 pulled upstream `triton` 3.9.0 into the same environment, both packages install the Python package `triton`, and afterwards every TLX kernel failed with `TypeError: Config.__init__() got an unexpected keyword argument 'ctas_per_cga'` | The image has one environment per toolchain, installs everything with `--no-deps` from hashed locks, and `selfcheck` fails the build when an environment has more than one distribution providing `triton`. Records carry `toolchain.triton_distributions` |
| The `fbtriton` 3.7.4 wheel fails the first call of the TLX attention tutorial | With `fbtriton` 3.7.4 from PyPI, the first call into the attention tutorial at the pinned commit raised `AttributeError` (`tlx.num_warps` is not in that release) and later calls ran | The image builds the fork from source at the commit of the tutorials instead of using that wheel. Any implementation whose first call fails and second call succeeds has the first error in `warmup.first_call_error`, so the failure is not mistaken for an unsupported shape |
| Building the fork takes long and needs network access | The fork's `setup.py` downloads its pinned LLVM build and NVIDIA tools; the C++ build runs with `BUILD_JOBS` (8) | Run the build on a node with at least 8 vCPUs; the Job fails after 120 minutes |
| Declared, not tested, GPU support | The "Runs on" column of [Implementations](#implementations) is what each implementation declares here (for example, tutorial 09's TMA needs compute capability 9.0); only the ones named in #167 are planned for verification (cuBLAS, Triton and SDPA on a light-tier GPU; TLX and FlashAttention 4 on `p6-b200`) | An implementation that fails on a GPU gives a record with the error |
| The float64 reference is slow on GPUs with little float64 throughput | Light-tier GPUs (`g6e`, `g7`) run float64 far slower than data-center GPUs; the reference of a large shape takes much longer than its timing | Use the `smoke` shapes there, or `--accuracy off` |
| Causal attention with `S_q != S_kv` is refused | The implementations align the causal mask differently (top-left or bottom-right) | Use equal lengths for causal cases |
| Autotuner timings are not this harness's timings | `config.candidates` are Triton's own `do_bench` timings (cold L2, not interleaved) | Use them to see the ranking of configs, the record's `ms_median` for the chosen one |
| The Ubuntu packages are not pinned | The base image is pinned by digest and the Nsight packages by version, but `build-essential`, `python3-dev` and the other `apt-get` packages install the versions of the archive on the day of the build | `selfcheck` checks what the measurements depend on (Python 3.12, the Python packages, the third-party files) |

## Neuron

The parts that would be shared with a Neuron backend are the CLI and its mode names, the shape tables, the round order, the statistics, the input distributions, the record (with `accelerator.type: neuron` and Neuron-specific fields under `accelerator` and `toolchain`) and `compare`. The parts that are separate, as [`../../../AGENTS.md`](../../../AGENTS.md) section 5 keeps profilers and runtimes separate, are where a Neuron backend would plug in: a device and toolchain description in place of `envinfo.py`, a timer in place of `timing.py`, NKI implementations in a module of their own with the interface of `impls.py`, and `neuron-profile` in place of `nsys` and `ncu` in `profile.py`; `--backend` selects among them. It is not part of this example.

## Re-pinning

The third-party sources are pinned in one place, `third_party/sources.tsv`. To move the TLX fork, change the commit of the three `facebookexperimental/triton` rows together (the compiler and the tutorials must come from one commit), put the SHA-256 of the new files in the `file` rows (`curl -fsSL https://raw.githubusercontent.com/REPOSITORY/COMMIT/PATH | sha256sum`), change `IMAGE_TAG` in step 1, rebuild and run the steps again. The pinned commits are [`778f87ccfcab15a452b3822e9137a44a85ec79b1`](https://github.com/facebookexperimental/triton/tree/778f87ccfcab15a452b3822e9137a44a85ec79b1) of `facebookexperimental/triton` (the TLX compiler and tutorials) and [`b7ddcf86c095de79527ba3098503e73158bb94bd`](https://github.com/triton-lang/triton/tree/b7ddcf86c095de79527ba3098503e73158bb94bd) of `triton-lang/triton` (tag `v3.9.0`, tutorial 09). Tutorial 09 is pinned to the commit of the Triton release that `requirements/upstream.lock` installs; move both together; `tests/0.static.sh` fails while the TLX commit of `sources.tsv` differs from the one the measurements of #167 were taken at, or while `README.md` does not name a pinned commit.

The locks are compiled with `uv` for Python 3.12 on x86_64 Linux, from PyPI only, and `tlx.lock` is `upstream.lock` without its `triton` entry:

```bash
cd examples/tools/kernel-bench/requirements
uv pip compile --no-build --generate-hashes --no-header --python-version 3.12 --python-platform x86_64-manylinux_2_39 --index-url https://pypi.org/simple upstream.in -o upstream.lock
uv pip compile --no-build --generate-hashes --no-header --python-version 3.12 --python-platform x86_64-manylinux_2_39 --index-url https://pypi.org/simple tlx-build.in -o tlx-build.lock
awk '/^triton==/{skip=1;next} skip&&/^    /{next} {skip=0;print}' upstream.lock > tlx.lock
```

When torch, triton or flash-attn-4 change, change `EXPECTED_TORCH` and `EXPECTED_UPSTREAM_TRITON` in `kernel_bench/selfcheck.py` with them. The Nsight versions are the build arguments `NSIGHT_*` of the `Dockerfile`; take them from the `Depends:` of `cuda-nsight-systems-13-2` and `cuda-nsight-compute-13-2` in the CUDA apt repository for the CUDA release of the base image.
