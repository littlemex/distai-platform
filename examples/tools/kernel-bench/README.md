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
2. The autotuners of the case's implementations forget their earlier choices, so that each case is tuned on its own shape and input distribution.
3. Each implementation, one after the other, is prepared (for a backward case this runs the forward pass) and called `--warmup` times (default 10). Compilation and autotuning happen here. Its configuration is read right after its own warm-up, before the next implementation runs, because two implementations can share one autotuner. When preparing or the very first call raises and the second attempt succeeds, the first error is kept in the record (`warmup.first_call_error`); when both fail, the record's `error` has both errors.
4. The output of the first call is compared with a float64 reference computed on the GPU (`--accuracy fp64`, default).
5. The timed rounds (`--rounds`, default 15): every round times every implementation once, in an order that rotates by one position per round. Each measurement is CUDA events around back-to-back calls, divided by the number of calls. The number of calls (`--launches`) is by default found per implementation after one untimed call: estimated from three calls and corrected until the batch takes at least 80 % of `--target-ms` (20 ms), with at most 1000 calls and three corrections, so a call shorter than about 16 microseconds gives a shorter batch.
6. One record per implementation: the median, 10th and 90th percentile of the per-round times, TFLOPS from the median, the accuracy, the configuration, and the per-round times.

The timed interval holds everything a call does: the Python wrapper, the output allocation (from PyTorch's caching allocator), the autotuner's lookup, autograd for backward cases, and the kernels. The record also keeps the host time to issue one call (`timing.cpu_issue_ms_rounds`, over the first 32 calls of a batch, before the launch queue can fill) and sets `timing.launch_bound` when it is at least 90 % of the device time: the GPU then waited for the host, and the number is the issue rate, not the kernel's speed. Small shapes with heavy wrappers are where this happens.

While the rounds of a case run, `nvidia-smi` polls the GPU's SM clock every 100 ms, and every record of the case keeps what it read (`timing.sm_clock`): the number of samples, the minimum, median and maximum SM clock, every clock event reason that was active, and in `slowdown` the reasons that hold the clock below what the work asks for (`sw_power_cap`, the thermal and hardware slowdowns). The samples cover the case as a whole, every implementation's rounds interleaved, so the records of one case carry the same values. `--no-clock-samples` turns this off; `profile` mode does not sample, because the profiler sets the clocks itself.

A replica of the Job does the same on another GPU. `compare` takes ratios to the baseline only inside one process on one GPU, round by round, and then shows how they vary across rounds and across GPUs.

## What is in this directory

| Path | What it is |
| --- | --- |
| `kernel_bench/` | The Python package. `cli.py` (modes), `runner.py` (bench and tune), `profile.py`, `compare.py`, `record.py` (the record and its check), `shapes.py` (shape tables, FLOP counts), `schedule.py` (round order), `stats.py`, `inputs.py` (distributions), `accuracy.py`, `timing.py`, `impls.py` (implementations), `triton_kernels.py` (the plain Triton GEMM), `tuned_store.py` (the JSON store behind [Reusing a tuned configuration](#5b-reusing-a-tuned-configuration)), `envinfo.py` (GPU, driver, versions), `clocks.py` (the SM clock while a case is timed), `third_party.py` (loads the pinned third-party files after checking their SHA-256), `selfcheck.py` (image build check). Only `triton_kernels.py` imports PyTorch and Triton when it is loaded; the other modules import them inside the functions that touch the GPU, and `compare` and `tuned_store` need only the Python standard library |
| `Dockerfile` | Two stages on the digest-pinned CUDA 13.2 development image. `tlx-build` builds the TLX fork of Triton from source at the pinned commit. `runtime` installs Nsight Systems and Nsight Compute at pinned package versions, fetches the third-party files and checks their SHA-256, and creates one Python environment per toolchain from the hashed locks; `kernel_bench.selfcheck` fails the build if an environment is not the expected one |
| `requirements/upstream.in`, `requirements/upstream.lock` | Toolchain `upstream`: torch 2.16.0, triton 3.9.0, flash-attn-4 4.0.0b45, nvidia-cutlass-dsl 4.9.0 and their dependencies, every one pinned with hashes |
| `requirements/tlx.lock` | Toolchain `tlx`: `upstream.lock` without its `triton` entry; Triton comes from the fork |
| `requirements/tlx-build.in`, `requirements/tlx-build.lock` | The build-only environment of the fork (its own `python/requirements.txt`, pinned) |
| `third_party/sources.tsv` | Every third-party source: repository, commit, path, SHA-256 and file name. The TLX compiler, its Blackwell and Hopper tutorials, and Triton tutorial 09 |
| `manifests/00-namespace.yaml` | The namespace; Pod Security `warn` and `audit` at `restricted` (the build Job warns, as expected; a bench or profile Job that warns is a defect) |
| `manifests/build-job.yaml` | Rootless BuildKit Job that builds the `Dockerfile` in the cluster and pushes it to Amazon ECR, as [`../gpu-debug/manifests/build-job.yaml`](../gpu-debug/manifests/build-job.yaml) does; the build context arrives as one tar file in a ConfigMap |
| `manifests/bench-job.yaml` | Indexed Job: `REPLICAS` Pods with one GPU each, each running `bench` or `tune` |
| `manifests/profile-job.yaml` | Job with one GPU running `profile`; it waits until the report has been copied out |
| `tests/0.static.sh` | Static checks: pinned images, hashed locks and `pip` flags, the third-party pins and the TLX commit, manifests render, Pod Security fields (only the rootless BuildKit container of the build Job is exempt, and the check is itself tested against weakened copies of the GPU Jobs), one GPU per Pod, Nsight Compute off by default, README sections and copy-pasteable command blocks, no environment-specific values. Needs `bash`, `python3` with PyYAML, `shellcheck` and `npx`, and fails when one is missing |
| `tests/1.unit.sh`, `tests/unit/` | CPU-only unit tests (pytest through `uv`): the record, the round order, the shape tables, the FLOP counts, and the measurement logic with fake implementations and timers (configuration capture, autotuner reset, warm-up retry, interleaving, launches per measurement, accuracy statistics, `compare`) |

## Implementations

| Op | Name | What | Configuration recorded as | Runs on (declared, see [Known issues](#known-issues)) |
| --- | --- | --- | --- | --- |
| gemm | `cublas` | `torch.matmul` | `library`, with PyTorch's reduced-precision flags | every GPU |
| gemm | `triton` | A plain Triton kernel of this package: no TMA, no warp specialization, autotuned over block sizes | `autotune`, the chosen config | compute capability 8.0 and newer |
| gemm | `triton-09-tma-persistent`, `triton-09-tma-persistent-ws` | `matmul_tma_persistent` of Triton tutorial 09 at `v3.9.0`, without and with warp specialization; B stored as N x K only | `autotune` | 9.0 and newer |
| gemm | `tlx-heuristic` | TLX Blackwell GEMM tutorial with its built-in shape heuristic | `heuristic`, the config the heuristic returned | 10.x, toolchain `tlx` |
| gemm | `tlx-autotune` | The same kernel, autotuned over its config space | `autotune` | 10.x, toolchain `tlx` |
| gemm | `tlx-hopper` | TLX Hopper GEMM tutorial: asynchronous copies into a multi-buffered shared-memory pipeline and asynchronous wgmma, with its one built-in config. It writes a float16 C whatever the inputs are and does not compile with B as a transposed view, so it runs with `--dtype fp16 --layout kn` only | `internal`, that config | 9.x, toolchain `tlx` |
| gemm | `inductor`, `inductor-tlx` | `torch.compile(mode="max-autotune-no-cudagraphs")` of `torch.matmul`, with TorchTLX off (`inductor`) or allowed (`inductor-tlx`, [`tlx_mode="allow"`](https://pytorch.org/blog/torchtlx/)): Inductor autotunes among the library call, its own Triton templates and, for `inductor-tlx`, the TLX templates of the active Triton, during the first call; every case compiles a new function with Inductor's caches off. A run without `--impl` takes neither; one run measures only one of the two (the first prepared; the other gives an error record): on an H100, `inductor` measured 0.216 ms on `442368 x 448 x 192` in a run that also had `inductor-tlx` and 0.282 ms in a run of its own, with the same generated code | `autotune`; `config.values.chosen` is `library`, `triton-template` or `tlx-template`, with `tlx_mode` and the generated kernel names | `inductor`: 8.0 and newer; `inductor-tlx`: 9.x and 10.x, toolchain `tlx` |
| attention | `sdpa-cudnn`, `sdpa-flash` | `torch.nn.functional.scaled_dot_product_attention` restricted to the cuDNN or the FlashAttention backend | `library` | 8.0 and newer |
| attention | `fa4` | FlashAttention 4, `flash_attn.cute.flash_attn_func` | `internal` | 9.x and 10.x |
| attention | `tlx` | TLX Blackwell attention tutorial (warp-specialized, pipelined, persistent) | `internal` | 10.x, toolchain `tlx` |
| attention | `tlx-hopper` | TLX Hopper attention tutorial (warp-specialized, pipelined, ping-pong between two MMA groups). Contiguous B x H x S x D only (`--attn-layout bhsd`), head dimension 128 or more (its config has `BLOCK_N=128` and asserts `BLOCK_N <= HEAD_DIM`), and for `bwd` a sequence length that is a multiple of 128 | `internal` | 9.x, toolchain `tlx` |

`python -m kernel_bench list` prints the shape tables and, on a GPU, whether each implementation is available there and why not. Without `--impl`, every available implementation runs; an implementation named in `--impl` that is not available gives a record whose `skipped` says why (not an error), and a name that does not exist is an argument error (exit status 2). See [Exit status](#exit-status).

The shape tables (`--shapes`): `paper` is Table 3 (GEMM, GB1 to GB16) and Table 6 (attention, AFC/AFN/ABC 1 to 5) of the TLX paper, [arXiv:2605.10905](https://arxiv.org/abs/2605.10905); `extra` are shapes outside those tables (a sequence length that is not a power of two, head dimension 64, M and N that are not a multiple of 128); `smoke` are small shapes for any GPU. Rows of the paper's attention table carry their own phase and mask; every other attention row takes `--phase` and `--mask`. Explicit shapes are `MxNxK` and `BxHxSxD`.

## Exit status

| Status | Meaning |
|---|---|
| 0 | At least one record was measured, and no record has an error or a failed accuracy check. Records of implementations that cannot run here (`skipped`) do not change this |
| 1 | A record has an error or a failed accuracy check (`compare` lists them) |
| 2 | An argument error (for example an implementation name that does not exist) |
| 3 | Nothing was measured: every selected implementation was skipped, or none is available for this op on this GPU and toolchain. For example `tune` with only `triton-09-tma-persistent-ws` on a GPU of compute capability 8.9 |

A Kubernetes Job shows 1 and 3 alike as `Failed`; the Pod's exit code and the records tell them apart.

## Prerequisites

- A cell built with [`infra/foundation/`](../../../infra/foundation/README.md) and [`gitops/`](../../../gitops/README.md), and `kubectl` pointing at it.
- A Karpenter NodePool with NVIDIA GPUs and the NVIDIA device plugin, with a CUDA driver that supports CUDA 13.2 (driver 595 or newer), whose nodes carry the taint `nvidia.com/gpu:NoSchedule`, for example the light-tier pool of [`gitops/cells/dp-a19-gpu-r3/capacity-pool/gpu.yaml`](../../../gitops/cells/dp-a19-gpu-r3/capacity-pool/gpu.yaml) (`g7`, `g6e`, `g5`). The `tlx`, `tlx-heuristic` and `tlx-autotune` implementations need a Blackwell data-center GPU (compute capability 10.x, for example `p6-b200`) and the two `tlx-hopper` implementations a Hopper GPU (compute capability 9.0, for example `p5`); both are usually a Capacity Block. The image is large (two PyTorch environments with their CUDA libraries on the CUDA development image; its size is not measured yet), so the GPU nodes need a root volume well above the 20 GiB default; the pool above sets `rootVolumeSizeGi: "100Gi"`.
- A NodePool for the build (`BUILD_NODEPOOL`) whose nodes have at least 8 vCPUs, 32 GiB of memory and a root volume of at least 160 GiB: the build Pod requests 120 GiB of ephemeral storage, and the node needs room beyond that for its own images and the kubelet. With the [capacity-pool chart](../../../gitops/charts/capacity-pool/README.md) that is `pool.rootVolumeSizeGi: "160Gi"`; the example GPU pool above sets `100Gi`, which is not enough, so either raise it or use another pool. On a smaller node the build Pod stays `Pending`. The build requests no GPU, but tolerates the GPU taint so that `BUILD_NODEPOOL` can be a GPU NodePool when no CPU NodePool has nodes this large.
- Outbound HTTPS from the build Pod to GitHub (the fork and the third-party files), PyPI, the LLVM and NVIDIA tool downloads of the fork's `setup.py` (not checked against a SHA-256 by this repository, see [Known issues](#known-issues)), and the CUDA apt repository.
- Permission to create an ECR repository and push to it, from the machine that runs the commands (`aws ecr get-login-password`).
- `aws`, `kubectl` (1.27 or newer, for the `batch.kubernetes.io` Pod labels), `sed`, `tar`, `base64`, `tr`, `grep`, `bash`, and `python3` 3.9 or newer for `compare` (standard library only).

## Permissions

| What | Needs | Why |
| --- | --- | --- |
| Creating and deleting the namespace (steps 2 and 7) | Cluster-scoped RBAC: `get`, `create` and `delete` on `namespaces`. Without them, an administrator creates the namespace with the commands of [Creating the namespace for a team](#creating-the-namespace-for-a-team) and deletes it at the end; the team cleans up inside it with the first block of step 7 | Namespaces are not namespaced |
| Everything else in the steps | `get` on the namespace object `NAMESPACE` itself (cluster-scoped, see [Creating the namespace for a team](#creating-the-namespace-for-a-team)), and namespace-scoped RBAC in `NAMESPACE`: `get`, `list`, `watch`, `create`, `patch` and `delete` on `configmaps`, `secrets`, `jobs` and `pods`; `get` on `pods/log`; `create` on `pods/exec` (also used by `kubectl cp`) | Derived from the commands of steps 2 to 7 |
| The bench and profile Pods | A namespace that allows Pod Security `restricted`: UID 1000, no capabilities, no privilege escalation, seccomp `RuntimeDefault`, no service account token | Timing and Nsight Systems' CUDA and NVTX tracing need nothing more. Nsight Systems runs with CPU sampling and context-switch tracing off (`--sample=none --cpuctxsw=none`), which would need the node's `perf_event` settings |
| Nsight Compute (`--profiler ncu`, off by default) | The node's NVIDIA driver must allow GPU performance counters for users that are not administrators: the kernel module parameter `NVreg_RestrictProfilingToAdminUsers=0`, which `/proc/driver/nvidia/params` shows as `RmProfilingAdminOnly: 0` | With the driver's default (`RmProfilingAdminOnly: 1`), `ncu` fails with `ERR_NVGPUCTRPERM`. The profile mode reads `/proc/driver/nvidia/params` and refuses with an error record before it starts `ncu`. The parameter is set when the driver loads, on the node (its AMI or user data); this example does not change nodes, and the alternative of giving the Pod `CAP_SYS_ADMIN` is not offered because it does not meet `restricted`. `kubectl -n "$NAMESPACE" exec POD -- grep RmProfilingAdminOnly /proc/driver/nvidia/params` shows the value on a node |
| The build Job | Seccomp and AppArmor `Unconfined` and `allowPrivilegeEscalation: true` for its `buildkit` container only, UID 1000, no privileged container, no service account token | Rootless BuildKit, as in [`../gpu-debug/README.md`](../gpu-debug/README.md#permissions); Pod Security `baseline` rejects the `Unconfined` profiles, so run the build in a namespace that does not enforce `baseline`. `tests/0.static.sh` allows this exception for that one container, which requests no GPU, and for no other |
| The build Job's `--oci-worker-no-process-sandbox` | Accepting that the build's `RUN` steps are not isolated from the BuildKit daemon's processes, which hold the registry login | The same trade-off as gpu-debug's build, described in its [Permissions](../gpu-debug/README.md#permissions) table. Here the `RUN` steps compile the TLX fork and run its `setup.py`, which downloads its pinned LLVM build |
| The AWS CLI calls of step 2 | IAM, on the repository `ECR_REPOSITORY`: `ecr:DescribeRepositories`, `ecr:CreateRepository` (when the repository does not exist yet) and `ecr:DescribeImages`; and `ecr:GetAuthorizationToken`, which IAM only grants on `Resource: "*"` | `ecr:DescribeImages` looks up the digest that the build pushed |
| The push of the build | IAM, on the repository `ECR_REPOSITORY`, for the identity whose token the build uses: `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload` and `ecr:PutImage` | Without them the build runs to the end and fails at the push |
| The registry login of the build | The ECR authorization token of the identity that runs `aws ecr get-login-password` | The token carries that identity's ECR permissions for 12 hours; step 2 deletes the Secret after the build. See gpu-debug's [Permissions](../gpu-debug/README.md#permissions) for how to narrow it |
| Deleting the repository (after step 7) | IAM: `ecr:DeleteRepository` on the repository | Only when the image is no longer needed |

Records and reports contain the node name and the GPU UUID of the GPU that measured them. Remove both before pasting a record where others can read it.

## Steps

The commands run from the root of a clone of this repository, in one shell. Set the values in the first block for your cell. `BUILD_NODEPOOL` and `GPU_NODEPOOL` are names of Karpenter NodePools (see [Prerequisites](#prerequisites) for what the build pool needs). `NAMESPACE` must be a namespace for this example only: step 2 creates it unless it exists, and step 7 deletes it with everything in it, but only when it carries the label `app.kubernetes.io/name=kernel-bench` that step 2 gives it. When you cannot create namespaces, an administrator creates it for you ([Creating the namespace for a team](#creating-the-namespace-for-a-team)).

`render` fills the placeholders of a manifest. For the bench and profile Jobs it refuses to run until `IMAGE_REF` (set by step 2) and `RUN_ID` are set, so that no Job starts with an empty image. `ARGS` must not contain `|`, `&`, `\` or `"`: `|` is the separator of the `sed` command, `&` and `\` are special in its replacement, and `"` would end the YAML string; `render` refuses them. `run_job` deletes the previous Job of the same name and waits until its Pods are gone, starts the new one, streams the logs of all its Pods into a file while it runs, and waits for the Job. Streaming matters because the Job controller deletes the Pods, and with them their logs, when `DEADLINE_SECONDS` passes; the records written before that stay in the file. When the Job has finished, `run_job` reads the logs once more and keeps that copy when it is not empty and has at least as many records (the stream may have stopped early, for example when the connection dropped or a replica was still `Pending`), and warns when the file has records of fewer replicas than `REPLICAS`. `compare` skips a record line that was cut off and names the file and line in its notes. Read that warning before running `compare`.

### 1. Set the environment

```bash
export AWS_REGION=us-west-2
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
: "${AWS_ACCOUNT_ID:?}"
export AWS_ACCOUNT_ID
export NAMESPACE=kernel-bench
export BUILD_NODEPOOL=build
export GPU_NODEPOOL=gpu
export ECR_REPOSITORY=kernel-bench
export IMAGE_TAG=kb-778f87cc-cuda13.2
export REGISTRY=${AWS_ACCOUNT_ID:?}.dkr.ecr.${AWS_REGION:?}.amazonaws.com
export IMAGE=${REGISTRY:?}/${ECR_REPOSITORY:?}:${IMAGE_TAG:?}
export HOLD_SECONDS=1800
export DEADLINE_SECONDS=10800
RESULTS_DIR=$(mktemp -d)
: "${RESULTS_DIR:?}"
export RESULTS_DIR
render() { if grep -q __IMAGE__ "$1"; then : "${IMAGE_REF:?run step 2 first}" "${RUN_ID:?}"; fi; case "${ARGS:-}" in *'|'*|*'&'*|*'\'*|*'"'*) echo "render: ARGS must not contain | & \\ or \"" >&2; return 1 ;; esac; sed -e "s|__PUSH_IMAGE__|${IMAGE:?}|g" -e "s|__IMAGE__|${IMAGE_REF:-}|g" -e "s|__NAMESPACE__|${NAMESPACE:?}|g" -e "s|__BUILD_NODEPOOL__|${BUILD_NODEPOOL:?}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL:?}|g" -e "s|__REPLICAS__|${REPLICAS:-1}|g" -e "s|__TOOLCHAIN__|${TOOLCHAIN:-upstream}|g" -e "s|__MODE__|${MODE:-bench}|g" -e "s|__RUN_ID__|${RUN_ID:-}|g" -e "s|__ARGS__|${ARGS:-}|g" -e "s|__HOLD_SECONDS__|${HOLD_SECONDS:?}|g" -e "s|__DEADLINE_SECONDS__|${DEADLINE_SECONDS:?}|g" "$1"; }
wait_job() { n=$(( ${DEADLINE_SECONDS:-10800} / 30 + 20 )); for ((i = 0; i < n; i++)); do st=$(kubectl -n "$NAMESPACE" get job "$1" -o jsonpath='{.status.conditions[?(@.status=="True")].type}' 2>&1) || { case "$st" in *NotFound*) echo "$st" >&2; return 1 ;; esac; sleep 30; continue; }; case " $st " in *" Complete "*|*" Failed "*) break ;; esac; sleep 30; done; kubectl -n "$NAMESPACE" get job "$1"; }
run_job() { kubectl -n "$NAMESPACE" delete job "$1" --ignore-not-found --cascade=foreground && render "$2" | kubectl -n "$NAMESPACE" apply -f - || return 1; for i in {1..120}; do n=$(kubectl -n "$NAMESPACE" get pod -l batch.kubernetes.io/job-name="$1" --field-selector=status.phase!=Pending -o name | wc -l) && [ "$n" -ge "${REPLICAS:-1}" ] && break; sleep 15; done; kubectl -n "$NAMESPACE" logs -f -l batch.kubernetes.io/job-name="$1" --tail=-1 --max-log-requests=16 > "$3"; wait_job "$1"; kubectl -n "$NAMESPACE" logs -l batch.kubernetes.io/job-name="$1" --tail=-1 --max-log-requests=16 > "$3.again" && [ -s "$3.again" ] && [ "$(grep -c '^{"record": "accelbench/v1alpha1"' "$3.again")" -ge "$(grep -c '^{"record": "accelbench/v1alpha1"' "$3")" ] && mv "$3.again" "$3"; rm -f "$3.again"; got=$(grep '^{"record": "accelbench/v1alpha1"' "$3" | grep -o '"replica": [0-9]*' | sort -u | wc -l); [ "$got" -ge "${REPLICAS:-1}" ] || echo "run_job: $3 has records of $got of ${REPLICAS:-1} replicas" >&2; }
cd examples/tools/kernel-bench
```

`wait_job` checks a Job every 30 s and returns when it is `Complete` or `Failed`, or 10 minutes after `DEADLINE_SECONDS`; it fails at once when the Job does not exist.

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
kubectl -n "$NAMESPACE" delete job kernel-bench-build --ignore-not-found --cascade=foreground
render manifests/build-job.yaml | kubectl -n "$NAMESPACE" apply -f - && wait_job kernel-bench-build
kubectl -n "$NAMESPACE" delete secret kernel-bench-push
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/kernel-bench-build --timeout=0s && kubectl -n "$NAMESPACE" logs job/kernel-bench-build -c buildkit | grep -E "^#[0-9]+ .*(ok: |FAIL: |pushing manifest)"
kubectl -n "$NAMESPACE" wait --for=condition=Complete job/kernel-bench-build --timeout=0s >/dev/null && IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

The `grep` shows the lines of `kernel_bench.selfcheck` for both environments (every line starts with `ok:`; a `FAIL:` line fails the build) and the push. For a failed build, `kubectl -n "$NAMESPACE" logs job/kernel-bench-build -c buildkit --tail=50` shows the reason. A build Pod that stays `Pending` is usually on a NodePool whose nodes are too small for its 120 GiB of ephemeral storage ([Prerequisites](#prerequisites)).

To use the image again later, set the environment of step 1 and look up the digest without the Job:

```bash
IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_DIGEST
export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}
echo "$IMAGE_REF"
```

### 3. Compare implementations on two GPUs of the light tier

Two replicas, each on one GPU, run the cuBLAS and plain Triton GEMMs on the small shapes and on GX6 (4000 x 4000 x 4000, not a multiple of 128), with three input distributions, and then the SDPA backends on the small attention shapes. The records are the lines of the container logs that start with `{"record": "accelbench/v1alpha1"`; `compare` picks them out of the saved logs. The Job's exit status is 1 when any record has an error or a failed accuracy check, so a `Failed` Job still has records; `compare` lists the errors (see [Exit status](#exit-status)).

```bash
export TOOLCHAIN=upstream MODE=bench REPLICAS=2 DEADLINE_SECONDS=10800
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-light-gemm
export ARGS="--op gemm --impl cublas,triton --shapes smoke,GX6 --dist normal --dist int:-8,8 --dist zeros"
run_job kernel-bench-run manifests/bench-job.yaml "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-light-attention
export ARGS="--op attention --impl sdpa-cudnn,sdpa-flash --shapes smoke --phase fwd"
run_job kernel-bench-run manifests/bench-job.yaml "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

`compare` prints one row per case, GPU model, toolchain and implementation; when the two replicas landed on different GPU models (the light tier mixes `g7`, `g6e` and `g5`), each model gets rows of its own and `compare` prints a warning. The rows of one shape with the three distributions show how much the input values change the time. The `x base` column is the ratio to the baseline (`cublas` for GEMM, `sdpa-cudnn` for attention), taken round by round inside each Pod: the median, in parentheses the 10th and 90th percentile of the per-round ratios (how much the ratio moves from round to round), and in brackets the smallest and largest per-Pod median. `unit spread` is how far the implementation's own median differs between its units, one process on one device each (`interleave_group_id`); it counts units, not a lookup of distinct physical GPUs in `accelerator.details`. Two units of the *same* run usually are two different physical GPUs, so the spread there is GPU-to-GPU, but two units that share one physical GPU across different runs also count separately -- a nonzero spread does not always mean the hardware differs, it can be two runs' own run-to-run noise on one card. A run that mixes toolchains for one implementation gets a row per toolchain actually used, not one row blending their ratios together. `launch-bound` after an implementation's name means its time is the host's issue rate, not the kernel's.

### 4. Compare TLX, Triton, FlashAttention 4 and the libraries on a B200

The same, with the `tlx` toolchain on a NodePool of `p6-b200` nodes (set `GPU_NODEPOOL` to it) and four replicas. `tlx-autotune` autotunes every shape during its warm-up, which makes the GEMM run much longer than the others, so it gets a longer deadline; to keep each Job short, split `--shapes` (for example `paper` and `extra`) into separate runs.

```bash
export TOOLCHAIN=tlx MODE=bench REPLICAS=4 DEADLINE_SECONDS=28800
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-gemm
export ARGS="--op gemm --impl cublas,triton-09-tma-persistent-ws,tlx-heuristic,tlx-autotune --shapes paper,extra"
run_job kernel-bench-run manifests/bench-job.yaml "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
export DEADLINE_SECONDS=10800
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-attention
export ARGS="--op attention --impl sdpa-cudnn,fa4,tlx --shapes paper,extra --phase fwd"
run_job kernel-bench-run manifests/bench-job.yaml "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

The attention rows also carry `mean abs err` (the larger of the outputs' mean absolute errors against float64, marked `!nonfinite=N` when an output had NaN or infinite elements, and `failed` when the accuracy check itself failed); each record also has `accuracy.outputs.NAME.ref_rounding`, the error of the float64 answer rounded to bf16, which is the floor for that number.

### 5. Run an autotuner and record its choice

`tune` runs only implementations that have an autotuner, and records, next to the timing of the chosen configuration, every candidate the autotuner measured (`config.candidates`, fastest first, each with Triton's `[median, p20, p80]` in ms) and the case it was tuned on (`config.tuned_on`). Here: the autotuners of the TLX GEMM and of tutorial 09 on GB6 and on GX3, a shape of the same category that is not in the paper's table. The heuristic configuration of the TLX GEMM is not tunable and runs in `bench` as `tlx-heuristic` (step 4).

On a GPU of compute capability below 9.0, such as the light tier, tutorial 09 and TLX cannot run and give `skipped` records; the plain `triton` GEMM is the autotuner that runs there (`--impl triton,triton-09-tma-persistent-ws` tunes `triton` and skips the other, exit status 0).

```bash
export TOOLCHAIN=tlx MODE=tune REPLICAS=1 DEADLINE_SECONDS=10800
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-b200-tune
export ARGS="--op gemm --impl tlx-autotune,triton-09-tma-persistent-ws --shapes GB6,GX3"
run_job kernel-bench-run manifests/bench-job.yaml "$RESULTS_DIR/$RUN_ID.log"
PYTHONPATH=. python3 -m kernel_bench compare "$RESULTS_DIR/$RUN_ID.log"
```

### 5b. Reusing a tuned configuration

Autotuning the TLX GEMM on a large shape can take minutes; `tune` (step 5) does it again on every run, on purpose, so that its `config` and `candidates` describe the case they were measured on. Two ways to reuse a config instead, for whoever genuinely wants the speed rather than a measurement of tuning itself:

**Triton's own on-disk cache**, within one machine. A persistent `TRITON_CACHE_DIR` makes Triton's `Autotuner` keep a disk-backed cache of `(config, timings)` keyed by a hash of the Triton build, the backend, the compiled kernel and the tuning key; it is not meant to travel between machines. `tune` mode still resets every autotuner at the start of every case (`impls.reset_autotuner`), so this cache plays no part there. `bench --allow-triton-disk-cache` opts a tunable implementation's autotuner into it for this run instead of a full reset, setting `cache_results` itself (so `TRITON_CACHE_AUTOTUNING=1` is only needed to opt in without this flag, e.g. for a plain Triton baseline run outside this harness): Triton still decides, by its own key, whether this case is a hit; the record says so too (`config.triton_disk_cache.hit`, read back from the same call Triton makes internally, not a key this module derives itself) while `config.source` stays `autotune`, since Triton's own autotuner still ran, cache-accelerated or not; on a hit, `config.tuned_on` is left out, since the chosen config may be from an earlier run, a different input distribution, or (for the plain Triton kernel, whose Triton-level tuning key is `M, N, K` only) a different layout, not necessarily this case's own. Triton's `check_disk_cache` also gives up and benchmarks instead whenever any candidate config sets a `pre_hook` (see Known issues), independently of this repository's code.

**A portable, per-device store**, across machines of the same GPU model and toolchain, following the JSON-file-per-device pattern vLLM uses for its `fused_moe` tuned configs. `--save-tuned-configs DIR` (`tune` only) writes, under `DIR/<op>/<impl>/<toolchain>/<device>.json` (`<toolchain>` is `toolchain.name`, e.g. `upstream` or `tlx`, so the `triton` implementation's two toolchains never share a file), the config of every record that genuinely autotuned, measured cleanly (no error, no failed accuracy check, not skipped) and used the default input distribution (the store has no distribution axis, matching Triton's own autotune key, which does not key on it either; a `--dist` other than the default is not saved, so repeated `--dist` flags cannot leave the store depending on which one happened to run last). `--use-tuned-configs DIR` (`bench` only) looks up the same path for this device, shape, dtype and layout; a hit replays that exact config with no benchmarking (`config.source: "cache"`) by narrowing the autotuner to the one matching candidate already in its own search space, not a reconstructed one, so a config no longer offered by the current kernel is a clean miss, not a wrong replay. A miss falls all the way back to a full autotune (`config.source` stays `autotune`) and, when `--allow-triton-disk-cache` was also given, still tries Triton's own cache above; either way `config.cache` names the store file, the lookup key, and `hit` (with `reason` on a miss), so the record always says which path ran. Two implementations that share one Triton autotuner object (the two Triton tutorial 09 variants) each get their own lookup and their own replayed config, including through the later, interleaved timed rounds: every call re-narrows the (possibly shared) autotuner to its own implementation's chosen config first (`impls.pin_config`), so neither implementation's call can silently run with the other's choice or force an unplanned retune mid-measurement.

`DIR` is a path inside whatever runs the process. Each `run_job` call here is its own Job, its own Pod, and its own filesystem (as steps 3-5 already rely on, since nothing here uses a PersistentVolumeClaim), so `tune` and `bench` only share a store when something moves it between them. On one machine (for example, a debug shell, or a Pod kept alive across two `kubectl exec` calls), `DIR` can be an ordinary local path. Across two separate Jobs there is no `kubectl cp`-able Pod to copy from once a Job has completed and its Pod is gone; [profile](#6-profile-one-case-with-nsight-systems) only works around this by holding its own Pod open (`HOLD_SECONDS`, found by the Job's UID) until its one report has been copied out. `tune --save-tuned-configs` would need the same kind of hold-open step, or a shared volume (a PersistentVolumeClaim, which this example deliberately has none of), to hand a store to a later `bench --use-tuned-configs` Job; this example does not wire either into `bench-job.yaml` or `manifests/build-job.yaml`'s ConfigMap-delivery pattern (see Known issues).

A third, narrower way to change what gets tuned in the first place, for the plain Triton GEMM only: pointing `KERNEL_BENCH_TRITON_CONFIGS` at a JSON file replaces its hardcoded search space (`triton_kernels.py`'s `CONFIGS`) with the list of `triton.Config`-shaped rows in that file, before `triton.autotune` ever sees it, with no code change. This repository's other tunable implementations (Triton tutorial 09, TLX) are pinned, hash-checked third-party files and are deliberately out of scope for this; see `triton_kernels.py`'s module docstring for the row format.

### 6. Profile one case with Nsight Systems

The profile Job runs one implementation on one shape under `nsys` and writes `RUN_ID-IMPL-SHAPE.nsys-rep` and `RUN_ID.jsonl` to `/results`. The records' `profile` block names the report and its SHA-256. The Pod then waits up to `HOLD_SECONDS` (holding the GPU) until the report has been copied out. The step finds the Pod by the UID of the Job it just created, so a Pod of an earlier run that is still terminating is never picked. The `kubectl cp` line lets the Pod finish only when the copy succeeded and both the records and the report are not empty; when only the copy failed, run that line again. When the profiler wrote no report (for example Nsight Compute on a node that does not allow GPU performance counters), that line never succeeds: read the error in the copied `RUN_ID.jsonl` (or the Pod's log) and release the GPU with `kubectl -n "$NAMESPACE" delete job kernel-bench-profile`.

```bash
export TOOLCHAIN=upstream
export RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)-profile
export ARGS="--op gemm --impl cublas --shapes GX1"
unset POD JOB_UID
kubectl -n "$NAMESPACE" delete job kernel-bench-profile --ignore-not-found --cascade=foreground
render manifests/profile-job.yaml | kubectl -n "$NAMESPACE" apply -f -
JOB_UID=$(kubectl -n "$NAMESPACE" get job kernel-bench-profile -o jsonpath='{.metadata.uid}')
: "${JOB_UID:?}"
for i in {1..60}; do POD=$(kubectl -n "$NAMESPACE" get pod -l batch.kubernetes.io/controller-uid="$JOB_UID" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null) && [ -n "$POD" ] && break; sleep 5; done
: "${POD:?}"
kubectl -n "$NAMESPACE" wait --for=condition=Ready "pod/$POD" --timeout=30m
for i in {1..240}; do kubectl -n "$NAMESPACE" logs "$POD" 2>/dev/null | grep -q "waiting for /results/.collected" && break; sleep 15; done
kubectl -n "$NAMESPACE" logs "$POD" | grep "profile exited with status"
kubectl -n "$NAMESPACE" cp "$POD:/results" "$RESULTS_DIR/$RUN_ID" && test -s "$RESULTS_DIR/$RUN_ID/$RUN_ID.jsonl" && find "$RESULTS_DIR/$RUN_ID" -name "$RUN_ID-*-rep" -size +0 | grep -q . && ls -l "$RESULTS_DIR/$RUN_ID" && kubectl -n "$NAMESPACE" exec "$POD" -- touch /results/.collected
PYTHONPATH=. python3 -m kernel_bench compare --include-profile "$RESULTS_DIR/$RUN_ID/$RUN_ID.jsonl"
```

With `--profiler ncu` the report is `RUN_ID-IMPL-SHAPE.ncu-rep`, or `.ncu-repz` from the Nsight Compute releases that write a compressed report (2026.4 does); the record's `profile.report` names the file that was written. Open the `.nsys-rep` file with Nsight Systems; the timed rounds are the NVTX ranges `kernel_bench/IMPL/roundN`, and nothing before them (compilation, autotuning, the accuracy check) is captured. `compare` leaves out records of `profile` mode unless given `--include-profile`, because their times were taken under a profiler. For Nsight Compute, add `--profiler ncu` to `ARGS` on a node that allows GPU performance counters (see [Permissions](#permissions)); it runs one round of one launch (also when `--rounds` is given; `--launches` overrides it) and profiles the first 10 kernels of the timed region (`--ncu-launch-count`, `--ncu-set`). On a node that does not, the Job fails and its record's `error` says why.

### 7. Clean up

The first block deletes what the steps created inside the namespace, and needs only the namespace-scoped permissions.

```bash
kubectl -n "${NAMESPACE:?}" delete job kernel-bench-build kernel-bench-run kernel-bench-profile --ignore-not-found
kubectl -n "${NAMESPACE:?}" delete configmap kernel-bench-build-context --ignore-not-found
kubectl -n "${NAMESPACE:?}" delete secret kernel-bench-push --ignore-not-found
```

With permission to delete namespaces, this deletes the namespace and everything in it, only when it carries the label that step 2 gives it. Without it, ask the administrator who created the namespace.

```bash
owner=$(kubectl get namespace "${NAMESPACE:?}" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}') && [ "$owner" = kernel-bench ] && kubectl delete namespace "$NAMESPACE" || echo "not deleted: missing, or not created by this example"
```

The records and the reports are in `RESULTS_DIR` on your machine. Copy what you want to keep elsewhere first; this deletes them:

```bash
rm -rf "${RESULTS_DIR:?}"
```

The ECR repository and the image stay. Delete them with `aws ecr delete-repository --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --force` when no longer needed.

### Creating the namespace for a team

For a team without cluster-scoped permissions, an administrator runs this from the root of a clone of this repository, gives the team the namespace-scoped permissions of [Permissions](#permissions) in it, and later deletes it with `kubectl delete namespace`. Step 2 looks the namespace up with `kubectl get namespace`, which needs `get` on that one namespace: a ClusterRole with `resources: ["namespaces"]`, `resourceNames` set to the namespace and `verbs: ["get"]`, bound to the team with a ClusterRoleBinding. Without it, that lookup is refused and the line then tries to create the namespace and fails; the team skips that line of step 2 instead.

```bash
export NAMESPACE=kernel-bench
sed -e "s|__NAMESPACE__|${NAMESPACE:?}|g" examples/tools/kernel-bench/manifests/00-namespace.yaml | kubectl create -f -
```

### Running the tests

The static checks and the unit tests need no cluster, no GPU and no AWS credentials. `0.static.sh` needs `bash`, `python3` with PyYAML, `shellcheck` and `npx`; `1.unit.sh` needs `uv`. From the root of a clone:

```bash
bash examples/tools/kernel-bench/tests/0.static.sh
bash examples/tools/kernel-bench/tests/1.unit.sh
```

## Reading a record

One JSON object per line, one per (implementation, case); `kernel_bench/record.py` defines and checks it.

| Field | What it holds |
| --- | --- |
| `record` | `accelbench/v1alpha1`, always the first key ([RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 4's field table names this field `record`); `schemas/accelbench-v1alpha1.json` is the full field-by-field JSON Schema, with an `x-compare` and an `x-public` annotation on every field |
| `record_id`, `run_id`, `attempt`, `replica`, `interleave_group_id`, `mode`, `time_utc` | `record_id` is `<run_id>/<replica>/<attempt>/<n>`, one sequence per process; `run_id` is shared by the replicas of a Job and resolved as in [RFC #169 section 14](https://github.com/littlemex/distai-platform/issues/169); `attempt` and `interleave_group_id` are one per process start; `mode` is `bench`/`tune`/`profile`/`sustained`; `replica` is an integer everywhere (the same type the `derived/` store path and the steps schema use) — the Job's completion index (`JOB_COMPLETION_INDEX`, falling back to `ACCELBENCH_REPLICA`), defaulting to `0` when neither is set; `time_utc` is the time of the record |
| `shape_key`, `case_id` | SHA-256 of the canonical JSON of, respectively, `(op, shape, dtype, layout)` and `(op, shape, dtype, layout, input)`; identical across every implementation of one case |
| `accelerator` | Common fields `type` (`nvidia-gpu`), `name`, `driver`, `index`; everything else (`uuid`, `compute_capability`, `multiprocessor_count`, `memory_bytes`, power limit, maximum SM clock, temperature and performance state at the start, `node`) is under `details` |
| `toolchain` | Common fields `name` (`upstream` or `tlx`) and `versions` (a map: Python, torch, triton, flash-attn-4, the CuTe DSL, cuDNN, the CUDA libraries); everything else, including `triton_distributions` (every installed distribution providing `triton`; more than one is the collision of [Known issues](#known-issues)), is under `details` |
| `impl`, `impl_source` | The implementation; for third-party code, the repository, commit, path and SHA-256 of the file that ran |
| `op`, `shape` | `gemm` or `attention`; the shape ID, its table, its dimensions, and for attention the phase and `causal` |
| `dtype`, `layout` | `bf16` or `fp16`; the stored shapes and strides of the inputs (for example `b.stored: NK`), and in `outputs` the shape and strides of the output each implementation returned |
| `input` | The distribution, its parameters and the seed |
| `config` | `source`: `library` (chosen inside cuBLAS or cuDNN), `internal` (the implementation's own dispatch), `heuristic` (a shape rule, no measurement), `autotune` or `cache` (a config loaded from the tuned-config store, no measurement this run; see [Reusing a tuned configuration](#5b-reusing-a-tuned-configuration)); `values`: the configuration that ran, when visible; `tuned_on` (the shape and distribution the autotuner ran on this case), present for `autotune` except on a Triton disk-cache hit (the chosen config may be from an earlier case) and, in `tune` mode, `candidates`; `cache` (present whenever `--use-tuned-configs` was given for this implementation): `store` (the file, `null` when the lookup itself failed), `key` (the lookup key, `null` likewise) and `hit` (`reason` when `false`); `triton_disk_cache` (present whenever `--allow-triton-disk-cache` was given and Triton's `check_disk_cache` ran for this implementation): `hit` |
| `timing` | `method` (`events` or `do_bench`), `method_version`, `rounds`, `rounds_completed`, `launches_per_round`, `warmup_calls`, `discarded_calls`, the L2 state, `order` (the schedule actually used: `design`, `seed`, `sets`, `balanced`, `positions`, `predecessors` — with the current rotate-by-one design (`design: "rotate-one"`), `balanced` is always `false` for three or more implementations, and for exactly two it is `true` only with an even `--rounds`; either way it is forced `false` for every implementation of a case where any one of them failed mid-run, since one failure breaks the balance the schedule assumed for the others too), `ms_rounds` (every round), `ms_min`/`ms_max`, `cpu_issue_ms_rounds` (host time to issue one call, every round; `events` only), `launch_bound` (true when that is at least 90 % of the device time) and `sm_clock` (the SM clock while the case's rounds ran, from `nvidia-smi`; `source` is null and `error` says why when nothing could be read, and the field is null with `--no-clock-samples` and in `profile` mode) |
| `ms_median`, `ms_p10`, `ms_p90` | Over the rounds, linear interpolation between ranks |
| `flops`, `tflops`, `flops_convention` | GEMM `2*M*N*K`; attention `4*B*H*S_q*S_kv*D`, halved when causal, times 2.5 for the backward pass |
| `accuracy` | The reference, and per output (`c`, `o`, or `dq`/`dk`/`dv`): `max_abs` and `mean_abs` over the finite elements (null when none is finite), `nonfinite` (the number of NaN or infinite elements), `elements`, `ref_abs_max` and `ref_rounding`; or `error` when the check failed for this implementation (for example an output of the wrong shape) or for the case (the reference itself failed). A failed check makes the exit status 1, as an `error` does |
| `warmup` | Number of warm-up calls and `first_call_error` (the error of the first attempt when the second succeeded) |
| `clock_policy` | `mode` is always `unknown` for now (locking and reading the GPU's clock back, [RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 5 step 8a, is not implemented here), with `evidence` explaining why, and `requested`/`limits` lists of `{name, value, unit}` filled in from `accelerator.details` when available; (B2) comparisons refuse records whose `clock_policy.mode` is `unknown` |
| `telemetry`, `window`, `harness`, `context` | Mostly reserved for later steps ([RFC #169](https://github.com/littlemex/distai-platform/issues/169) sections 5 to 7). Every record `bench`/`tune`/`profile` write sets `telemetry` to `{"sampler": {"enabled": false, "interval_ms": null}, "source": null, "data": null}` (no sampler attached yet) and `window` to `[]`; a record `migrate` produces from a #168 line leaves `telemetry` `null` instead, since #168 never recorded anything to migrate it from. `context` fields are `null`/`{}` ("nothing known"). `harness.version` is this package's own version at measurement time (`harness.commit`/`plugins` stay `null`/`[]`) |
| `origin` | Null, or `{run_id}` of the workload run this bench run was triggered from (see [RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 14); only ever set for a single-case run |
| `profile` | In `profile` mode: `tool`, `tool_version`, `capture`, `clock_control`, `returncode`, `coexistence`; the report file itself (its path, SHA-256 and size) is in `artifacts`, not here |
| `artifacts` | A list of files the record points at (for example the `profile` mode's report): `path`, `sha256`, `bytes`, `kind`, `tool`, `tool_version` |
| `error` | Null, or why this implementation has no timing for this case; a record with an error has `ms_median`, `ms_p10`, `ms_p90` and `tflops` null (`timing.ms_rounds` keeps the rounds measured before the error) |
| `skipped` | Null, or why this implementation was not run for this case because it cannot run here: the GPU's compute capability, the toolchain, or (in `tune`) no autotuner. A skipped record has no timing result and is not an error; `error` and `skipped` are never both set |

`kernel_bench migrate` reads records written by the previous schema (`kernel-bench/v1`, [#168](https://github.com/littlemex/distai-platform/issues/168)) and writes them back out as `accelbench/v1alpha1`, filling in the fields the old schema never had (documented, one choice per field, in the module's own docstring):

```bash
python -m kernel_bench migrate old-run.log another-old-run.log --out migrated.jsonl
```

`--out` must not already exist (`migrate` never appends to it: a second run against the same file would assign new, unrelated `interleave_group_id`s, so pass every input file to one run instead). A migrated record's `timing.method_version` is always `"0"`, which is `key` under every comparison (A, B1, B2) — a migrated record never groups with a record `bench`/`tune` wrote (`method_version` `"1"`), so migrated and new records in the same file compare only among themselves, never against each other.

`--timer do_bench` uses `triton.testing.do_bench` (median, L2 cleared before every call) inside the same interleaved rounds, as a cross-check. Its numbers measure cold-L2 calls and are not comparable with `events` numbers; `compare` keeps the two apart.

`kernel_bench/comparability.py` is the single source of truth for which fields group records together, which are informational, which only warn when they differ, which field every comparison varies over (`impl`, never part of a group's own key), which field tells two units inside one group apart (`interleave_group_id`), and which records are excluded outright as an error or a skip before grouping ever starts: it reads the `x-compare` annotation `kernel_bench/schemas/accelbench-v1alpha1.json` carries on every field (one of `A`, `B1`, `B2`, [RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 4), rather than each comparison hand-coding its own key. `kernel_bench/compare.py` itself never checks a field's name to make one of these decisions; it only ever asks `comparability` for the answer. `compare --comparison` picks which of the three comparisons the CLI runs (default `ratios`; the flag's values are named for what they do rather than the RFC's bare `b1`/`a`/`b2`, which mean nothing without the RFC open next to the terminal -- they are still exactly RFC #169 section 4's (B1), (A) and (B2) underneath):

- `ratios` (RFC (B1), `kernel_bench.compare.summarize`) divides records into each other only inside one process on one device, that is one `interleave_group_id`, and pairs the rounds (both records must have completed the same number of rounds; otherwise it gives no ratio for that pair and prints a warning). Modes and accelerator models (`accelerator.name`) are separate rows; toolchains are not a *grouping* key (`toolchain.name`/`toolchain.versions` are `warn` under B1, not `key`) — a run that mixes toolchains for one implementation is one group, with one warning naming the toolchains that differ, but still gets a row per toolchain actually used, not one row blending their ratios together. Two records of the same implementation in one such group are a duplicate; the first is kept and a warning printed. When the median SM clock of a case was below 90 % of the GPU's maximum SM clock, or a slowdown reason was active, `compare` prints one warning per run and unit (`interleave_group_id`) with the number of such cases and the lowest median. The default baseline depends on `accelerator.type` (`nvidia-gpu`: `cublas` for GEMM, `sdpa-cudnn` for attention); records of another accelerator type need `--baseline`, or that accelerator type's rows are left out with a warning (not a hard failure).
- `per-group` (RFC (A), `kernel_bench.compare.compare_a`) is comparison (A): grouped by `interleave_group_id` and `case_id` (both `key` under A), it pairs every implementation against the baseline inside that one process, one device run, with no cross-run pooling. A group with no baseline configured or defaulted is skipped with a warning rather than silently dropped -- `--baseline` is not a hard requirement here the way it is for `ratios`.
- `absolute` (RFC (B2), `kernel_bench.compare.compare_b2`) is comparison (B2): absolute times across runs and devices, grouped by the fields `B2` marks `key` (including `toolchain.versions`, unlike B1). It needs no baseline at all (`--baseline` is informational display only) but refuses every record whose `clock_policy.mode` is still `unknown` ([RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 5 step 8a is not implemented here, so today this refuses everything).

With `--json`, standard output holds only the rows and the errors and warnings go to standard error — `--json` is for a caller that wants the raw rows, not a publishing format, and refuses to combine with `--format md`/`--format csv` for exactly that reason. `--format md`/`--format csv` render the same rows as a GitHub-flavoured Markdown table or RFC 4180 CSV instead of the default fixed-width text, meant to be published: `per-group` and `absolute` opaque their own `run`/`replica`/`run_ids` columns in place, and `ratios` (which has no run id column of its own) gets one, `source_run_ids`. Every one of the three also runs each row's own record through `kernel_bench.export.export_record` before reading any cell off it — `shape`, `accelerator`, `toolchain`, `input`, `impl`, `dtype`, `phase`, `timer` and the differing-versions column alike — and reduces `layout`/accuracy error/warnings the same way `export --public` does — a published table can never carry more than `export --public` would publish for that same record ([RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 4, finding F4). `--deny-file`/`--show-secrets` work the same way here as for `export --public` (below), checked against the batch of records a comparison's own rows come from.

Every opaque substitute this produces is consistent only for the lifetime of one `compare` call (one shared `ExportState`, the same rule `export --public`'s own `ExportState` already follows across one of *its* calls). A separate `compare --format md` run, or a separate `export --public` run over the same records, starts its own fresh state, each with its own random nonce baked into every substitute it hands out — so the same real `run_id` *never* gets the same substitute across two different invocations or two different tools, not merely "is not guaranteed to": a published table and a separately published export of the records behind it cannot be joined back together by substitute alone, by construction, every time. Tracing one published artifact back to the run it came from, across tools and invocations, is not implemented here; `export --public --map-out <file>` traces substitutes back to their real values *within* the one export call that produced them (see below), which is as far as this goes.

## Publishing records and derived files (`export --public`)

`export --public` scrubs internal information out of `accelbench/v1alpha1` records and `accelbench/derived/v1alpha1` files before they leave this repository ([RFC #169](https://github.com/littlemex/distai-platform/issues/169) section 9). `compare --format md/csv` publishes the same way: every cell of a published table is read off a record's own `export.export_record` result, never off the raw record, so a published table can never carry a cell `export --public` would not itself publish.

```bash
kernel_bench export --public records.jsonl derived.json \
  --out public.jsonl --derived-out-dir public-derived/ \
  --map-out map.json --deny-file deny.txt
```

### Options

| Option | Required | Meaning |
|---|---|---|
| `--out PATH` | yes | Where the scrubbed records are written, one JSONL line each. Refused outright when it already exists, even an empty file — a concurrent export's own just-created file is also empty until its first flush, so emptiness is never evidence this path is safe to reuse; one export call writes one new file, never appends to a file an earlier export already wrote |
| `--derived-out-dir DIR` | only when a `derived/` file is among the inputs | Where each scrubbed `derived/` file is written, at its own rebuilt `derived/<replica>-<attempt>/<n>/<extractor>-<version>.json` path. Must itself be empty up front; two inputs of the same batch resolving to the same output path are refused before `--out` is touched at all |
| `--map-out PATH` | no | Opt-in and private: `{field: {key: published_value}}` for every substitute this call handed out, so the operator who ran the export can trace a published value back to the real one later. `key` is the real value's own JSON form for most fields; for a handful scoped per record (`accelerator.index`, `accelerator.details.uuid`, `replica`, `artifacts[].path`) it is instead a `[record_id, real_value]` pair, so two different records that happen to report the same raw value never collide into one entry. Must not already exist, must not resolve to the same file as `--out` (checked by filesystem device/inode, not only by path string, so a collision that is only a matter of letter case on a case-insensitive filesystem is still caught) or to anywhere inside `--derived-out-dir`, and is created exclusively with owner-only (`0600`) permissions before any public content is written |
| `--deny-file PATH` | no | One internal team/customer name per line that no field of this schema holds on its own. Checked against every field of every record in the batch, matched case-insensitively, **even a field that is otherwise allow-listed or governed** — unlike the batch's own auto-collected known values, a deny-file term is never exempted and never subtracted |
| `--show-secrets` | no | Includes the actual matched text in a `PublicExportLeak` refusal's error message and in `compare`'s own notes; without it, a refusal or a note names only a field path, a category or a count, so a CI log never becomes a second place the value it is refusing to publish gets written to |

Every input file's own `"schema"`/`"schema_version"` says which kind it is; `export` refuses a file whose major schema version it does not recognize rather than guess at its shape.

**The known-value check has one operational limit: it only ever looks for a value of 6 characters or more.** A shorter internal name (a two- or three-letter team abbreviation) is not harmless just because it is short, since a short name can still be distinctive in context — this limit exists only so the check does not flag every short, ordinary word in a record as "known sensitive" by accident. With the allow-lists and formats above closed, this limit is acceptable as defence in depth, not as the primary defence; an operator who knows of a short internal name should put it in `--deny-file`, which has no length limit of its own.

### What each field becomes

| Field | Becomes |
|---|---|
| `accelerator.details.uuid`, `accelerator.index` | A run-local, 0-based index; the same index names the same device throughout one export, scoped per (replaced) `run_id` and replica so two different records that happen to report the same raw value never collide in `--map-out`'s own mapping |
| `replica` | The same run-local-index treatment, scoped per (replaced) `run_id` |
| `run_id`, `attempt` | A per-export-consistent opaque substitute (either can hold a user-chosen name); two records of the same run still carry matching substitutes. `record_id` is rebuilt from the replaced `run_id`/`replica`/`attempt` |
| `origin`, `impl_source`, `context.namespace`/`pod`/`node`/`env` | `null` (`{}` for `env`), never left out — every one is required by the schema and an exported record must still satisfy it. `accelerator.details.node` is dropped the same way (not required) |
| `error`, `accuracy.error`, `timing.sm_clock.error`, `warmup.first_call_error` | Only the exception type name, and only when that name is one of Python's own builtin exceptions or a short, explicitly named list of this project's own (`export._ALLOWED_EXCEPTION_TYPE_NAMES`) — a name shaped like `*Error` that is not on that list is redacted outright, since the shape alone does not say the name is real |
| `accuracy.outputs` | An output name outside this module's own known operator names (`c`, `o`, `dq`, `dk`, `dv`) gets a per-export-consistent opaque substitute; every output's own known numeric keys, and its `ref_rounding` child's own two numeric keys, cross raw unchanged, but only when actually a JSON number or `null` — a non-finite float (`NaN`/`Infinity`/`-Infinity`), a string, or any other shape is dropped instead of kept raw, since a later `json.dumps(..., allow_nan=False)` would otherwise refuse mid-write. An `error` child goes through the same exception-type-only treatment as the row above |
| `implementation.provenance.source_uri` | Rebuilt to a canonical, minimal form that discards everything else in the path — `https://<host>/<org>/<repo>` when the host is `github.com`/`raw.githubusercontent.com` and the `org/repo` is one this package's own `third_party/sources.tsv` already pins, or `https://pypi.org/project/<name>/` when the host is `pypi.org`/`files.pythonhosted.org` and `<name>` is an approved package name read from that same path or a wheel filename — any other host, org/repo, or package name is replaced with a per-export opaque token instead. `implementation.provenance.compiler_flags` is dropped |
| `artifacts[].path` | A generated name keeping only the file extension (`artifact-<n>.<ext>`), scoped the same way as `accelerator.index` so two records writing to the same relative path never collide in `--map-out` |
| `timing.order.positions`/`predecessors` (keys and values) | Keyed and valued by implementation name, so each one goes through the exact same per-export substitute the top-level `impl` field itself gets (`export._impl_substitute`), never a separate allow list of its own — a `positions`/`predecessors` entry and the record's own `impl` field always agree on the same substitute for the same real name. `positions`' own value is always an integer or a list of integers, never anything else; `predecessors`' own value is a list, substituted element by element, never as one opaque blob for the whole list |
| `toolchain.versions` (keys) | A package name outside this field's own `x-public-allow-keys` gets a consistent per-export substitute, never dropped — two toolchains whose real versions genuinely differed must still differ after export |
| A `derived/` file's own `data` | Always `{}` (required by the envelope's own schema, so the key stays); only the envelope (`extractor`, `extractor_version`, `details_schema`, `sha256`) and the rebuilt `record_id` are exported |

**Every other field** either crosses raw because its value is a member of a real JSON Schema `enum`/`const` the recording schema already declares for its own reasons, or a member of that field's own export-only `x-public-allow`/`x-public-allow-keys` list (grounded in a real, already-existing closed vocabulary this package's own code defines — `impls.REGISTRY`, `shapes.OPS`, `inputs.NAMES`, the handful of real GPU model names this project's own code names, and so on), or matches one of four strict, named per-field *formats* this module validates independently of any schema `pattern` (a plain number; a version in loose PEP 440/semver form; a cloud instance-type shape such as `p5.48xlarge`; an ISO 8601 timestamp) — or else it is replaced with a per-export opaque token. A field with none of these for its own strings is `x-public: "replace"`, not `"keep"` with nothing backing it: `tests/unit/test_export.py::test_every_keep_string_field_has_an_enum_an_allow_list_or_a_format` walks both schema files and fails the moment a future field is added as `keep` with no enum, no allow list and no format, including an *open* `keep` dictionary (`additionalProperties: true` with no declared `properties`) whose own keys or values have nothing governing them. None of this is a restriction on what `record.check` accepts at recording time — every allow-list and format lives only in an `x-public*` annotation `export.py` reads, or in `export.py`'s own validators, never in a `type`/`enum`/`pattern`/`propertyNames` added to the recording schema for export's convenience. A fourth, narrower mechanism covers `implementation.provenance.commit`/`library_sha256`: each crosses raw only when it matches its own export-only `x-public-allow` **pattern** (a plain 40-/64-character hex-digit length check, never one of the four named formats above, and never a pattern `record.check` itself enforces); a real SHA-1/SHA-256 digest contains a run of twelve consecutive decimal digits often enough, by chance alone, that treating every hex string shaped that way as a leak would misfire on ordinary records far more than it would catch anything real, so an account-id-shaped run inside an otherwise valid hex digest is a documented limit of this check, not a gap closed elsewhere in this file.

All four named formats above — plain number, version, instance type, and ISO timestamp alike — pass through one further, independent gate before crossing raw: `export._has_unbounded_digit_or_ipv4_shape` opaques a value instead, whatever format it otherwise matches, when it contains a run of ten or more consecutive decimal digits anywhere, or four dot-separated decimal groups each one to three digits long (an IPv4 address's own shape, wherever it sits, not only in a version's own dotted release component). Ten is chosen to sit below the shortest run this rule exists to catch — a 12-digit account id — while staying above every digit run any of these four formats ever legitimately needs whole: an 8-digit `YYYYMMDD` dev-release date (`2.7.0.dev20250101`) and a 9-digit nanosecond-precision ISO timestamp fraction (`2026-12-25T00:00:00.123456789Z`) both still cross raw unchanged, since neither reaches ten digits. A `toolchain.versions` entry's own local part (after a literal `+`) is checked the same way, on top of its own, separate known-public-tag allow list (`_known_public_local_part_ok`): a local part such as `"git1234567890a"` matches that allow list's own git-hex-tag shape but still fails this gate on its ten-digit run, and is replaced with a per-export opaque token the same as any other value this gate catches.

Independently of the schema, `export.find_internal_leaks` scans every string *and every JSON number* the exported object carries for internal-looking patterns (an absolute filesystem path, a `file:`/`cache:` URI, an e-mail address, an IPv4 address, a 12-digit account-like number, an `ip-<n>-<n>-<n>-<n>` node name, a GPU UUID, an `s3://` URI, an internal hostname of three or more dot-separated labels) — dictionary keys as well as values, whatever the field's own declared pattern — and `export_record`/`export_derived` raise `PublicExportLeak` if it finds anything, including on a field annotated `keep`. A handful of fields are exempt from one category each, always by name or by the format that already approved them, never by a blanket "this field is keep": the IPv4-address category, only on `toolchain.versions`' own values, and only for a package *and* major.minor version both on an explicit, named list whose real versioning genuinely uses four numeric parts — not for the major version alone, since a real package name paired with a genuine major but a fabricated minor (`"nvidia-cublas": "13.52.10.20"`, when cuBLAS has so far only ever shipped major `13` as `13.0.x.x`) is exactly as plausible a private address as any other four-part value. `cudnn`/`nvidia-cudnn-cu13` are exempt for major `8` only at minor `9` (the only four-part release that major has shipped) and for every minor under major `9` (which has shipped more than one); `nvidia-cublas` is exempt for every minor under major `12` and for major `13` only at minor `0` (its only four-part release so far) — every other package under `toolchain.versions` (`torch`, `triton`, and so on), and every scalar `version`-format field outside `toolchain.versions` entirely (`accelerator.driver`, `harness.version`, `implementation.provenance.compiler_version`, `tool_version`, `extractor_version`), gets no such exemption: a four-part value there (a real four-part package version such as `9.5.1.17` parses exactly like an IPv4 address) is replaced with a per-export opaque token instead of crossing raw, never aborted; the 12-digit-account-id category, on `flops` and `bytes`, whose own magnitude is unbounded by design and ordinarily lands on exactly twelve digits for a realistic kernel or profile; and the internal-hostname category, on any field whose own `x-public-allow` names a strict `format` (a version such as `3.3.0rc1`, an instance type such as `ml.p5.48xlarge` all have the same dot-separated, letter-bearing shape the hostname check looks for). `source_uri` needs no exemption of its own at all: it is always rebuilt to one of two fixed, already-approved shapes (`https://<host>/<org>/<repo>` or `https://pypi.org/project/<name>/`) before it ever reaches this scan, never any part of the original free-text path, so there is nothing in it this or any other leak category could find in the first place.

A second, independent check (`export._check_no_leaks`) also refuses a record whose original, already-known-sensitive values (a dropped or replaced field's own real content, collected across the whole batch an export call processes, before any record in it is scrubbed) still turn up anywhere in the exported result, catching a value that looks ordinary on its own but is known internal in context. This batch-wide collection already subtracts this schema's own vocabulary and the public op/phase taxonomy, so an ordinary word that happens to be both a schema property name and a real, unrelated record's own field value is never mistaken for a leak; `--deny-file`'s own terms are never subtracted this way, by design.

`export.safe_context_env` is the environment-variable allow list of section 9 ("environment variables are recorded from an allow list only"), built from the run-identity variables `kernel_bench/ids.py` already defines (`ACCELBENCH_RUN_ID`, `ACCELBENCH_RUN_KIND`, `ACCELBENCH_REPLICA`, `ACCELBENCH_ATTEMPT`, `ACCELBENCH_ORIGIN_RUN_ID`) plus `CI`/`GITHUB_ACTIONS`. `context.env` is always `{}` in this example today (no caller fills it in from the process environment yet), so this function has nothing to filter in practice yet; it exists so a future caller that does populate `context.env` has one place to apply the allow list rather than inventing its own.

Section 9's history scan ("before extraction, the full history is scanned for secrets, internal paths, account identifiers, e-mail addresses and IP addresses") is step 7 of [RFC #169](https://github.com/littlemex/distai-platform/issues/169) and applies to a future repository extracted *from* this one, not to this directory today; it is not implemented here.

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
| The `fbtriton` 3.7.4 wheel fails the first call of the TLX attention tutorial | With `fbtriton` 3.7.4 from PyPI, the first call into the attention tutorial at the pinned commit raised `AttributeError` (`tlx.num_warps` is not in that release) and later calls ran | The image builds the fork from source at the commit of the tutorials instead of using that wheel. Any implementation whose preparation (for backward cases, the forward pass) or first call fails and whose second attempt succeeds has the first error in `warmup.first_call_error`, so the failure is not mistaken for an unsupported shape; when both fail, `error` has both |
| `triton-09-tma-persistent` fails with bf16 on the `tlx` toolchain | Tutorial 09 converts the result to float16 whatever the input dtype is and relies on the descriptor store casting it to the descriptor's type, which upstream Triton does since [triton-lang/triton#6236](https://github.com/triton-lang/triton/pull/6236). The TLX fork dropped that cast ([`6067faedf8`](https://github.com/facebookexperimental/triton/commit/6067faedf8)), so with bf16 inputs on an H100 the compile fails with `'tt.descriptor_store' op descriptor block and tensor element types must match` and the record has an `error`; the same call on the `upstream` toolchain passes. Reported as [facebookexperimental/triton#6852](https://github.com/facebookexperimental/triton/issues/6852) | Run tutorial 09 with `--toolchain upstream`, or with `--dtype fp16` on `tlx` |
| Building the fork takes long and needs network access | The fork's `setup.py` downloads its pinned LLVM build and NVIDIA tools; the C++ build runs with `BUILD_JOBS` (8) | Run the build on a node with at least 8 vCPUs; the Job fails after 120 minutes |
| The fork's build downloads are not checked by this repository | The LLVM build and the NVIDIA tools (`ptxas` and others) that the fork's `setup.py` downloads are fixed in version by the fork's commit (`cmake/llvm-hash.txt`, `cmake/nvidia-toolchain-version.json`), but neither the `Dockerfile` nor `sources.tsv` checks their SHA-256; every other download of the build is checked (the locks, the commit of the fork, the third-party files). These `RUN` steps also share a process namespace with the BuildKit daemon, which holds the registry login (`--oci-worker-no-process-sandbox`, [Permissions](#permissions)) | Not verified in this example. Fetching these archives in a separate step with pinned SHA-256 values and handing them to `setup.py`, or building without the registry login and pushing from a separate container, would close it |
| A Job that reaches its deadline loses its Pods | When `activeDeadlineSeconds` (`DEADLINE_SECONDS`) passes, the Job controller deletes the running Pods, and with them their container logs, which hold the records. How long the runs of steps 3 to 5 take is not measured | `run_job` streams the logs into a file while the Job runs, so the records written before the deadline are kept; raise `DEADLINE_SECONDS` or split `--shapes` for long runs |
| A small kernel can measure the host, not the GPU | When issuing a call (the Python wrapper, allocation, the autotuner's lookup, autograd) takes as long as the kernel runs, the GPU waits and the time is the issue rate; implementations with heavier wrappers then look slower | Records mark this as `timing.launch_bound` and `compare` as `launch-bound`; compare such rows only with that in mind, or use larger shapes |
| The GPU lowers its clock under sustained load | On an H100 SXM (700 W power limit, maximum SM clock 1980 MHz), the median SM clock of the GEMM `paper` cases with cuBLAS and Triton was 1365-1680 MHz with `sw_power_cap` active; only the smallest case ran at 1830 MHz. A longer sweep holds the clock lower than a short run of the same case | Compare records only at a similar `timing.sm_clock`; `compare` warns about cases timed with the clock held down. Polling the clock did not measurably change the timings: between a run with `--no-clock-samples` and one with sampling, the median per-case ratio was 1.0006 (cuBLAS) and 1.0051 (Triton), with single cases between 0.96 and 1.05; between two runs with sampling it was 0.9993 and 0.9976, with single cases between 0.96 and 1.02 |
| Declared, not tested, GPU support | The "Runs on" column of [Implementations](#implementations) is what each implementation declares here (for example, tutorial 09's TMA needs compute capability 9.0); only the ones named in #167 are planned for verification (cuBLAS, Triton and SDPA on a light-tier GPU; TLX and FlashAttention 4 on `p6-b200`) | An implementation whose declared requirement the GPU does not meet gives a `skipped` record; one that fails on a GPU it declares gives a record with the error |
| The float64 reference is slow on GPUs with little float64 throughput | Light-tier GPUs (`g6e`, `g7`) run float64 far slower than data-center GPUs; the reference of a large shape takes much longer than its timing | Use the `smoke` shapes there, or `--accuracy off` |
| Causal attention with `S_q != S_kv` is refused | The implementations align the causal mask differently (top-left or bottom-right) | Use equal lengths for causal cases |
| Autotuner timings are not this harness's timings | `config.candidates` are Triton's own `do_bench` timings (cold L2, not interleaved) | Use them to see the ranking of configs, the record's `ms_median` for the chosen one |
| Every case is tuned again | The autotuners forget their choices at the start of every case, so a run with several distributions tunes each shape once per distribution, which takes longer than tuning it once | This is what makes `config` and `candidates` describe the record's own case; [Reusing a tuned configuration](#5b-reusing-a-tuned-configuration) is the opt-in way around it |
| Concurrent `tune --save-tuned-configs` writers can race | Two Jobs writing to the same store file at once can each read the file before the other's write, so the slower writer's entries silently replace the faster one's at the read-modify-write level | Not solved here; step 5's `REPLICAS=1` for `tune` already avoids this for an unrelated reason (serializing autotuning cost itself) |
| The tuned-config store has no cross-Job or cross-machine transport | `--save-tuned-configs`/`--use-tuned-configs` only read and write a local path; moving it between two Jobs needs the same kind of hold-open step `profile` uses for its report (`kubectl cp` out, then in), or a shared volume, neither of which this example wires in | Not wired into `bench-job.yaml` here; see [Reusing a tuned configuration](#5b-reusing-a-tuned-configuration) |
| `--allow-triton-disk-cache` never hits for the two Triton tutorial 09 implementations | Triton's own `check_disk_cache` (not this repository's code) gives up and benchmarks instead of checking the disk whenever any candidate config has a `pre_hook`; tutorial 09's `matmul_kernel_tma_persistent` sets one (`matmul_tma_set_block_size_hook`) on every config, by design, for both the plain and warp-specialized variants that share it | `--use-tuned-configs` is unaffected: a store hit narrows the autotuner to one config before Triton's own cache code ever runs, so it is never reached either way |
| `--use-tuned-configs` is not wired into `profile` mode | `profile` takes exactly one implementation and one shape and could reasonably replay a stored config too, but only `bench` reads the store | Left for a follow-up; `tune --save-tuned-configs` and `bench --use-tuned-configs` are unaffected |
| Two configs differing only in `pre_hook` match the same stored entry | A store entry only records the JSON-serializable part of a config (`config.values`, which already drops `pre_hook`/`post_hook` when serializing any record); `use_cached_config` matches it back against the kernel's *live* search space by that same JSON value, so the hook itself survives replay, but if two live configs happened to differ only in their `pre_hook`, the match cannot tell them apart and the first one in the search space wins | None of today's four tunable implementations' configs set a `pre_hook`; not fixed here for the case where one would |
| The Ubuntu packages are not pinned | The base image is pinned by digest and the Nsight packages by version, but `build-essential`, `python3-dev` and the other `apt-get` packages install the versions of the archive on the day of the build | `selfcheck` checks what the measurements depend on (Python 3.12, the Python packages, the third-party files) |

## Neuron

The parts that would be shared with a Neuron backend are the CLI and its mode names, the shape tables, the round order, the statistics, the input distributions, the record (with `accelerator.type: neuron` and Neuron-specific fields under `accelerator` and `toolchain`) and `compare`. The parts that are separate, as [`../../../AGENTS.md`](../../../AGENTS.md) section 5 keeps profilers and runtimes separate, are where a Neuron backend would plug in: a device and toolchain description in place of `envinfo.py`, a timer in place of `timing.py`, NKI implementations in a module of their own with the interface of `impls.py`, and `neuron-profile` in place of `nsys` and `ncu` in `profile.py`. The runner already takes its device operations as an object (`runner.CudaDevice`) and the timer as a function, and `compare` takes its default baseline per `accelerator.type`, so a Neuron backend adds its own; a command-line option to choose the backend would come with it. It is not part of this example.

## Re-pinning

The third-party sources are pinned in one place, `third_party/sources.tsv`. To move the TLX fork, change the commit of the six `facebookexperimental/triton` rows together (`tlx-compiler`, `tlx-gemm`, `tlx-attention`, `tlx-hopper-gemm`, `tlx-hopper-attention` and `tlx-license`: the compiler, the tutorials and the license must come from one commit), put the SHA-256 of the new files in the `file` rows (`curl -fsSL https://raw.githubusercontent.com/REPOSITORY/COMMIT/PATH | sha256sum`), change the default of `KERNEL_BENCH_TLX_COMMIT` in `tests/0.static.sh` and the commit named in this README (here and in [Known issues](#known-issues)) to the new commit, change `IMAGE_TAG` in step 1, rebuild and run the steps again. The pinned commits are [`778f87ccfcab15a452b3822e9137a44a85ec79b1`](https://github.com/facebookexperimental/triton/tree/778f87ccfcab15a452b3822e9137a44a85ec79b1) of `facebookexperimental/triton` (the TLX compiler and tutorials) and [`b7ddcf86c095de79527ba3098503e73158bb94bd`](https://github.com/triton-lang/triton/tree/b7ddcf86c095de79527ba3098503e73158bb94bd) of `triton-lang/triton` (tag `v3.9.0`, tutorial 09). Tutorial 09 is pinned to the commit of the Triton release that `requirements/upstream.lock` installs; move both together; `tests/0.static.sh` fails while the TLX commit of `sources.tsv` differs from the one the measurements of #167 were taken at, or while `README.md` does not name a pinned commit.

The locks are compiled with `uv` for Python 3.12 on x86_64 Linux, from PyPI only, and `tlx.lock` is `upstream.lock` without its `triton` entry:

```bash
cd examples/tools/kernel-bench/requirements
uv pip compile --no-build --generate-hashes --no-header --python-version 3.12 --python-platform x86_64-manylinux_2_39 --index-url https://pypi.org/simple upstream.in -o upstream.lock
uv pip compile --no-build --generate-hashes --no-header --python-version 3.12 --python-platform x86_64-manylinux_2_39 --index-url https://pypi.org/simple tlx-build.in -o tlx-build.lock
awk '/^triton==/{skip=1;next} skip&&/^    /{next} {skip=0;print}' upstream.lock > tlx.lock
```

When torch, triton or flash-attn-4 change, change `EXPECTED_TORCH` and `EXPECTED_UPSTREAM_TRITON` in `kernel_bench/selfcheck.py` with them. The Nsight versions are the build arguments `NSIGHT_*` of the `Dockerfile`; take them from the `Depends:` of `cuda-nsight-systems-13-2` and `cuda-nsight-compute-13-2` in the CUDA apt repository for the CUDA release of the base image (13.2.1 now).
