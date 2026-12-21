# Debugging GPU jobs with LLDB's accelerator plugin: what was measured (issue #81)

This note records the measurements behind issue [#81](https://github.com/littlemex/distai-platform/issues/81) and the example [`examples/tools/gpu-debug/`](../../examples/tools/gpu-debug/README.md). It answers one question: can a team use LLDB's new accelerator plugin interface, with the NVIDIA backend, on its own GPU job on this platform, and for what?

Facts in this note were captured on 2026-12-20, between about 16:00 and 19:30 UTC, except the section "Found while verifying the example", which was captured on 2026-12-21. The backend is on a fork that changes daily, so treat every behavior below as a property of the pinned commit, not of LLDB in general.

## Answer

Use it for post-mortem analysis of GPU core files and for debugging small, isolated kernels. Do not use it on a live training or rollout process. The GPU side of a running process is only visible when the process was started with `CUDA_MODULE_LOADING=EAGER`, and with the backend tested, an `EAGER` process that the debugger attached to (even CPU-only, without resuming it) never resumed correctly after the detach. A process started the default way (lazy module loading) can be attached on the CPU side and keeps running afterwards, but its GPU side is not visible.

## What was tested

| Item | Value |
| --- | --- |
| Debugger | LLDB from [`clayborg/llvm-project`](https://github.com/clayborg/llvm-project) branch `meta-nvidia`, commit [`ebc66f26`](https://github.com/clayborg/llvm-project/tree/ebc66f262920ab78385b12fb42be1c9e37a57dfb) (`lldb version 22.0.0git`), Release, `LLDB_ENABLE_NVGPU_PLUGIN=ON`, Python 3.12 scripting |
| Upstream state | The plugin interface, its gdb-remote packets and a mock plugin are in LLVM 23.1 ([llvm/llvm-project#198907](https://github.com/llvm/llvm-project/pull/198907)); the GPU dynamic loader is on `main` only ([#217393](https://github.com/llvm/llvm-project/pull/217393)). The NVIDIA (`NVGPU`) and AMD (`AMDGPU`) backends exist only on the fork |
| Background | Meta's post [Extending LLDB to debug applications that span CPUs and GPUs](https://engineering.fb.com/2026/11/09/developer-tools/extending-lldb-to-debug-applications-that-span-cpus-and-gpus/) (2026-11-09) |
| Nodes | 2 x `g7.48xlarge` (8 x NVIDIA RTX PRO 4500 Blackwell each, sm_120, 2 EFA interfaces each) |
| Driver | 595.91.07 (CUDA debugger API 13.2.172); CUDA toolkit in the image 13.0 |
| Cluster | Amazon EKS 1.37, Amazon Linux 2023 GPU nodes, NVIDIA device plugin |
| RL workload | GRPO from [`awslabs/awsome-distributed-ai` `examples/training/miles` at `f29a252a`](https://github.com/awslabs/awsome-distributed-ai/tree/f29a252a946b35f0f51343d22a18b753ad58e25d/examples/training/miles), disaggregated (`COLOCATE=false`): trainer (Megatron) and rollout engines (SGLang) on separate GPUs |
| Small programs | CUDA programs written for the test: a vector add, a shared-memory kernel, a device `assert`, an illegal-address store, a kernel that spins until told to stop, a fixed-work kernel launched in a loop, a two-GPU program; a Triton 3.6 vector add; the TLX (`triton-utlx` 3.9.0.post26) warp-specialization tutorials; a PyTorch training loop (two 4096 x 4096 linear layers, AdamW) |

The NVIDIA backend needs two things on the node, and the NVIDIA container toolkit already provides both to any Pod that requests `nvidia.com/gpu`: the driver's `libcudadebugger.so.1` of the same version as the driver, and the `/dev/nvidia*` device files (including `nvidia-uvm-tools`). The CUDA debugger API headers are vendored in the fork, so building needs no CUDA toolkit; only compiling CUDA programs does. The fork's documentation states that a build reads GPU core files and attaches to drivers of the same CUDA major release (13.x here) and not of another.

## What the debugger sees on sm_120

| Item | Result |
| --- | --- |
| GPU target | Created both when the program is launched under LLDB and when LLDB attaches to an `EAGER` process; shown as `NVIDIA GPU Session (nvptx64-nvidia-cuda)` next to the CPU target |
| Threads | Listed as block and thread ranges; SM, warp and lane are in `thread info -j` |
| Backtrace | Yes, including device functions (`__assert_fail` called from the kernel) |
| Registers | `R`, `P`, `UR`, `UP`, `PC`, `errorPC`, `threadIdx` and others |
| Memory | Global, generic, local and shared, with `memory read -p <space> <address>` |
| SASS disassembly | Yes, through `nvdisasm` |
| Breakpoints | By kernel name, by `.cu` line and by Triton `.py` line; a breakpoint set before the kernel is loaded stays pending and is resolved when the module loads |
| Instruction step | `step-inst` advances one instruction; `step-over` can stop in another warp that hits a breakpoint |
| Device exceptions | Stops at `CUDA Exception(12): Warp Assert` and `CUDA Exception(30): Warp MMU Fault at <errorPC>`, with `errorPC` mapped to the source line |
| Interrupt | `process interrupt` on the GPU target stops the GPU in 0.135 s while the CPU keeps running |
| GPU core files | `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1` writes an 11-20 MB `.nvcudmp`; writing it took about 10 s (0.9 s without the core file). `target create --core` opens it as a GPU target with the same threads, exception, `errorPC` line, variables (`-G`), registers, global memory and SASS as the live session |
| Variables | With `-G` only. With `-lineinfo`: lines, function names, registers and SASS, no variables |
| Triton 3.6 | Kernel name, `.py` line (and `.py` line breakpoints), registers, SASS. No variables. `TRITON_DISABLE_LINE_INFO=1` removes the line mapping (line breakpoints stay pending), not the kernel name |
| TLX warp specialization | The `async_tasks` tutorial compiles and runs on sm_120; warps 0-3 and 4-7 of one block are seen at different PCs and `.py` lines (83 and 71). Task names are not shown |
| Python frames | No. The C stack shows `_PyEval_EvalFrameDefault` once; Python function names and lines are not shown. `py-spy dump --native` shows them |
| Thread names | Only names set at the OS level (`pt_autograd_0`, `cuda-EvtHandlr`); a Python `threading.Thread(name=...)` shows as `python3` |
| Fork's own tests (`lldb/test/API/gpu/nvidia`, 12 directories) | 22 of 24 files pass; the 2 stepping files fail 7 of their methods (a step during another warp's exception did not stop within 60 s, no stop reason for `stepi` over `WARPSYNC`, wrong line after `next` on a divergent branch). They ran with 2 in parallel, which the fork documents as able to miss GPU stops on drivers older than API 13.5 |

Behaviors that look wrong were found along the way and added to [#49](https://github.com/littlemex/distai-platform/issues/49): `cudaDeviceSynchronize` returns success after a device exception when the program runs under LLDB (without LLDB it returns `an illegal memory access was encountered`); a breakpoint removed with `breakpoint delete -f` stopped the GPU again (seen 4 times); the other lanes of a warp that asserted show a PC that is not code; `lldb -b` (batch mode) does not wait for the GPU to stop before running the next command in a live session.

## Constraints

| Item | Compared with | Result |
| --- | --- | --- |
| Attach time | Start of the attach | CPU stopped after 1.065-1.072 s; GPU target created and stopped after 1.386-1.406 s (3 runs). Detach 4.7-5.4 s |
| GPU stop time at a breakpoint | Number of threads that stop | 1.2 s for 8,192 threads; 1.7 s for 16,384; 25-49 s for 125,952 |
| Slowdown while attached and running | The same process before the attach | x1.011-1.014 for a 5.2 ms kernel (192.9 to 190.3 launches/s); x1.127 for a 0.53 ms kernel (1,878.5 to 1,667.5). Both are about +0.067 ms per launch. Back to the original rate after the detach |
| Another process on another GPU | The other process while the first one's GPU is stopped for 20 s | Not stopped: 192.8 to 192.7 launches/s |
| Another GPU of the same process | The same program without LLDB | Stopped: stopping GPU 0 for 9 s stopped the ticker on GPU 1 (largest gap 1.000 ms to 11,031 ms) |
| A process launching short kernels at a high rate | The same program with a 5.2 ms kernel, which attached 3 of 3 times | A 0.02 ms kernel at about 51,800 launches/s, and the PyTorch training loop: the GPU target was not created within 181-183 s, the process stopped making progress at the attach and did not resume after the detach (3 of 3). `cuda-gdb` attached to the same program and detached without stopping it (51,646 to 51,693 launches/s) |
| A process started with lazy loading (the default) | - | The driver refuses the GPU side: `Late attaching of a debugger that does not support CUDA lazy loading is not supported.` The CPU side attaches, stops the process for 2.7-3.0 s, and the process continues after the detach |
| An `EAGER` trainer or rollout process, CPU-only attach without continuing | The same job without the attach | After the detach the driver loads `libcudadebugger.so.1` into the process (8 of 8 processes attached) and its next CUDA call (`cudaGetDevice`) blocks forever. Rollout scheduler: one engine's 8 requests never finished, the rollout stayed at 56 of 64 for more than 7 minutes with no NCCL timeout, no Ray error and no SGLang watchdog. Trainer rank 0: NCCL watchdog after 600 s, `SIGABRT` 60 s later, while Ray still showed `RUNNING` for more than 3 minutes |
| An `EAGER` process, GPU attach | - | The GPU target of a busy trainer or SGLang scheduler never stopped within 60 s (attach to detach 64 s). In R1, the training phase of the step that was attached took 89.1 s against a median of 23.9 s (x3.7) |

Starting the job with `EAGER` did not change its speed on its own (two-node run with EFA: 24.05 s per step against 24.13 s with lazy loading).

## The RL runs

GRPO from the awsome-distributed-ai miles example, with changes needed for this cell: no KubeRay or FSx for Lustre in the cell, so plain Pods and a Service for Ray and node-local storage; and sm_120 needed `--attention-backend unfused`, `--attention-dropout 0.0`, `--hidden-dropout 0.0`, `--attention-softmax-in-fp32` and `--accumulate-allreduce-grads-in-fp32`, because Transformer Engine's fused attention produced NaN log-probabilities and gradients. Evaluation was turned off during the measured steps. Every answer reached the 1,024-token limit, so the reward and the gradient norm stayed 0: these runs measure step time, not learning.

| Run | Model | Trainer | Rollout | Transport | Step time (median, from rollout 1) | Breakdown (median) |
| --- | --- | --- | --- | --- | --- | --- |
| R1 | Qwen3-0.6B | 1 node, TP1 x DP2 = 2 GPUs | 4 engines x 1 GPU, same node | Within the node | 33.0 s | Training 23.1 s, waiting for generation 11.2 s, weight sync 0.074 s |
| R2 socket | Qwen3-1.7B | Node B, TP2 x DP2 = 4 GPUs | Node A, 6 engines x 1 GPU | `NCCL_NET=Socket` (TCP over the primary network interface) | 25.35 s | Generation 9.65 s, training 14.95 s, weight sync 0.094 s |
| R2 EFA | Qwen3-1.7B | Same | Same | EFA (aws-ofi-nccl 1.19.0, libfabric `efa-direct`, 2 interfaces) | 24.13 s (4.8% shorter) | Generation 8.48 s (1.17 s shorter), training 15.02 s, weight sync 0.094 s |

miles' `update_weights_time` reads 0.094 s for both transports because it measures until the host has queued the broadcast and the RPC has returned, not until the transfer completes.

## Socket and EFA as seen from the debugger

The weight sync of the disaggregated job is an NCCL broadcast from the trainer to the rollout engines. The same broadcast was run outside miles: 3.2 GiB (7 buckets of 512 MiB, bf16) from 1 rank on node B to 6 ranks on node A, timed to `torch.cuda.synchronize()` on every rank, 5 times.

| Measured | Socket | EFA |
| --- | --- | --- |
| Broadcast complete (median of 5) | 1.73 s (1.99 GB/s) | 0.205 s (16.8 GB/s), x8.4 |
| Host enqueue only | 0.3 ms | 0.3 ms |
| GPUDirect RDMA | - | Not used: `GPU Direct RDMA Disabled for GPU 0 / HCA 0 (distance 9 > 5)` and `HCA 1 (distance 8 > 5)` |

miles' own weight-sync timer cannot show the 1.5 s difference in transfer time. The 1.17 s shorter generation phase with EFA is consistent with the transfer being waited for at the start of the next generation, but that attribution was not measured directly.

```mermaid
flowchart LR
  subgraph S["NCCL_NET=Socket (1.73 s)"]
    s1[GPU trainer] --> s2["proxy thread: ncclSocketProgress -> __send"] --> s3[TCP] --> s4[GPU rollout]
  end
  subgraph E["EFA (0.205 s)"]
    e1[GPU trainer] --> e2["host memory (no GPUDirect RDMA)"] --> e3[EFA x 2] --> e4["proxy thread: fi_cq_read -> efa_rdm_pke_copy_payload_to_ope"]
  end
```

CPU-side attaches (lazy processes, no continue) compared the two transports:

| Compared | Socket | EFA |
| --- | --- | --- |
| Loaded communication libraries | `libnccl`, `libnccl-net` (aws-ofi-nccl), `libfabric`, `libefa`, `libibverbs` | The same; the broadcast process additionally loads `libcudart.so` through aws-ofi-nccl |
| Thread count during generation | Trainer rank 0: 141; SGLang scheduler: 34 | The same |
| NCCL proxy thread when idle | `pthread_cond_wait < ncclProxyGetPostedOps` | The same |
| NCCL proxy thread during the transfer | Sender: `__send < socketProgressOpt < socketProgress < ncclSocketProgress < ncclNetSocketTest < sendProxyProgress < progressOps < ncclProxyProgress` | Receiver: `efa_rdm_pke_copy_payload_to_ope < efa_rdm_pke_proc_ctsdata < efa_rdm_cq_process_wc < efa_rdm_cq_poll_ibv_cq < efa_rdm_cq_progress < ofi_cq_readfrom < efa_rdm_cq_readfrom < fi_cq_read < sendrecv_cq_process < nccl_net_ofi_sendrecv_req::test < nccl_net_ofi_test`: libfabric copies the payload on the CPU, which matches GPUDirect RDMA being disabled |
| Stopping the sender or a receiver for about 2 s during a transfer | One broadcast: 1.44 s to 3.26 s | One broadcast: 0.22 s to 2.28 s |
| GPU side | Not comparable (see the constraints) | Not comparable |

`NCCL_NET=Socket` still loads aws-ofi-nccl and libfabric, so neither the module list nor the thread list tells the two transports apart. Only the stack of the NCCL proxy thread in the middle of a transfer does. The EFA weight sync of the real job finished in about 0.2 s, faster than an attach triggered from the job's log line (about 1.1 s late) could reach it; the socket one (1.4-1.7 s) was caught by triggering on the receive rate of the network interface, with the proxy threads of both sides spinning in `sched_yield`.

## Cost of looking at a running job

All on lazy processes of the two-node job, CPU side only.

| Observation | Process stopped for | Effect | Job |
| --- | --- | --- | --- |
| One attach to the scheduler during generation | 2.9 s | Generation 11.80 s (median 9.67 s) | Continued |
| One attach to trainer rank 0 during training | 3.0 s | Training 17.98 s (median 14.62 s) | Continued |
| Attach, backtrace, detach once per second, 20 times, trainer | 3.1 s the first time, 0.6 s after | That step 32.49 s (median 25.33 s, x1.28) | Continued |
| The same on one of the 6 schedulers | Same | Generation 1.7 s and 2.1 s longer | Continued |
| `py-spy dump --nonblocking` once per second, 20 times | Not stopped (0.01 s per sample) | No visible change (24.10 s, 24.12 s); 2 of 20 samples failed on the trainer, 9 of 20 on the scheduler | Continued |
| `ray stack` (blocking `py-spy --native` inside) | 8.2 s over 6 processes | No visible change (25.33 s); needs `sudo` in the container | Continued |
| Scheduler held stopped for 60 s | 62.9 s | The trainer finished its step, then waited 60.7 s in the next weight sync's "pause generation" RPC with its 4 GPUs at 0%; no NCCL timeout, no Ray error; resumed 1 s after the release | Continued |

A sampling profiler built on the debugger (the third row) was rejected: each sample stops the process for 0.6-3.1 s.

## Permissions

| Item | Result |
| --- | --- |
| `kernel.yama.ptrace_scope` | 0 on the EKS Amazon Linux 2023 GPU node, and in the Pod |
| Same UID, a process that is not a child | Attaches with the default capabilities, with `SYS_PTRACE` added, with `drop: [ALL]`, and with a Pod Security `restricted` security context (UID 65534, `NoNewPrivs`, seccomp `RuntimeDefault`) |
| When `SYS_PTRACE` is needed | The target runs as another UID (`Operation not permitted` without it), or the target holds capabilities the debugger does not |
| `kubectl debug --target=<container> --profile=general` | An ephemeral container in the team's own namespace reaches the GPU side of an `EAGER` process, with no cluster administrator, when its image sets `NVIDIA_VISIBLE_DEVICES` (the miles image used here sets `all`; see the last section). The executable has to be given as `/proc/<pid>/root/<path>` with `target create` before the attach, otherwise the GPU target did not appear within 60 s. `--profile=baseline` was refused when the target container had `SYS_PTRACE` and the debugger did not |
| Pod Security `baseline` | Rejects `SYS_PTRACE` (`non-default capabilities`) and `hostPath`. Accepts the default security context and `shareProcessNamespace: true` |
| Pod Security `restricted` | A Pod that meets it can still attach to a same-UID process on the CPU side. The GPU side was not tried under `restricted` |
| GPU visibility | An image that sets `NVIDIA_VISIBLE_DEVICES=all` (the miles image does) makes every GPU of the node visible to a Pod or ephemeral container that requests none, including GPUs allocated to other Pods. This is a tenancy concern, not a debugger one |

## Existing tools

| Tool | CPU | GPU | Python frames | Stops the job | Vendors | Fit for this platform |
| --- | --- | --- | --- | --- | --- | --- |
| LLDB with the accelerator plugin | Native | Warps, lanes, registers, memory, core files | No | Yes | NVIDIA and AMD through one interface | Post-mortem and isolated kernels |
| `cuda-gdb` | Native | Equivalent | Through gdb's Python support | Yes; did not hang on the short-kernel program | NVIDIA | The safer live GPU debugger on NVIDIA today |
| `py-spy` / `ray stack` | Python and native | No | Yes | No (`--nonblocking`) | - | Where the trainer and rollout CPUs are |
| PyTorch Flight Recorder | Collective records | No | - | No | NCCL | Which rank a hung collective waits for |
| Nsight Systems | Timeline | Kernel timeline | NVTX ranges | No | NVIDIA | GPU efficiency |
| DCGM ([#33](https://github.com/littlemex/distai-platform/issues/33)) | - | Utilization metrics | - | No | NVIDIA | Idle GPUs |

No comparable GPU-side debugger was found in the AWS Neuron SDK documentation for Trainium and Inferentia.

## Found while verifying the example

Measured on 2026-12-21 at about 01:00 UTC with the image that [`examples/tools/gpu-debug/`](../../examples/tools/gpu-debug/README.md) builds (the same fork commit, built on the CUDA 13.2 development image, run on Ubuntu 24.04) on a `g7.2xlarge` (1 x RTX PRO 4500 Blackwell, the same driver) and a `c7a.medium` with no GPU.

| Item | Result |
| --- | --- |
| Build | Rootless BuildKit in the cluster, 8 vCPUs: 23 and 25 minutes (two builds) from the Job's start to the push; the image is 149 MB compressed |
| GPU core file, then the process | With `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1` only, the driver writes the core file (11,813,868 bytes for the `-G` program) and the process aborts (exit code 134). With `CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0` added, it writes the core file and the program continues: `cudaDeviceSynchronize` returns `no error`, exit code 0. Without either variable: `an illegal memory access was encountered`, exit code 1 |
| CPU core file | `kernel.core_pattern` in the Pod is the node's, `\|/usr/lib/systemd/systemd-coredump %P %u %g %s %t %c %h`; `ulimit -c 0` in the container did not stop the shell from reporting `core dumped` |
| `CUDA_COREDUMP_FILE` with `%h.%p` | Expands to the host name (the Pod name) and the process ID |
| Core file on the CPU node | No `/dev/nvidia*`, no `libcuda` or `libcudadebugger` in the linker cache; LLDB reads the same threads, exception, `errorPC` line, variables and registers as on the GPU node |
| CPU-side attach from a `kubectl debug` ephemeral container | Without help, LLDB does not find the target container's `libcuda.so.1` (it exists only in the target container), and the frames in the driver have no module. `target create /proc/PID/exe` and `target modules search-paths add / /proc/PID/root/` before `process attach` resolve them (`cuCtxSynchronize_v2`). The process kept running: 953 launches per second before, 909-911 in the second of the attach, 953 after |
| GPU devices in an ephemeral container | An ephemeral container of an image that sets no `NVIDIA_VISIBLE_DEVICES`, added to a Pod that was allocated a GPU, has no `/dev/nvidia*`; the Pod's own container has them and `NVIDIA_VISIBLE_DEVICES` set to its GPU's UUID. The ephemeral container that reached the GPU side in the experiments above ran an image with `NVIDIA_VISIBLE_DEVICES=all` |
| Interactive session through a pipe | LLDB waited for the GPU to stop at the device exception and at a breakpoint by kernel name (all 1,024 threads at the kernel's first statement). With `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1` set, the driver printed `CUDA coredump is not supported with other CUDA debugging tools. Disabling coredump.` |

## Decision

Ship [`examples/tools/gpu-debug/`](../../examples/tools/gpu-debug/README.md) for what works today without touching a live job: an image with LLDB built from one pinned commit of the fork, producing GPU core files and reading them on a GPU node or on a CPU node, and a CPU-side attach with `kubectl debug`, with the constraints above as known issues. The example is re-pinned when the NVIDIA backend lands in an LLVM release.
