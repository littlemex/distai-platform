# LLDB (forked NVIDIA GPU plugin) UI captures on sm_120

Captured 2026-12-21 22:45-23:18 JST on a g7.2xlarge (1 GPU) of the verification cell, in one Pod of `radixark/miles@sha256:ca0bb593dd6f4011b444f64d478b72c213e4c70421f4d7f94e593a709562429e` (root) with the LLDB tarball (sha256 `cf269ec2...a9c9`) unpacked to `/opt/lldb`, `tmux` from apt, and the TLX venv (`triton-utlx==3.9.0.post26`). Versions are in `00-env.txt`:

- GPU / driver: `NVIDIA RTX PRO 4500 Blackwell Server Edition, 595.91.07`
- `lldb version 22.0.0git (https://github.com/clayborg/llvm-project.git revision ebc66f262920ab78385b12fb42be1c9e37a57dfb)`
- tmux 3.4, nvcc 13.0 (V13.0.88), torch 2.11.0+cu130, system triton 3.6.0, TLX venv triton 3.9.0

Image A (the gpu-debug example image) was not built: its Dockerfile has no `tmux` and runs as UID 1000, so per the brief every capture uses Image B.

## Files per capture

| File | What it is |
| --- | --- |
| `NN-name.ansi` | `tmux capture-pane -e -p -t s` (with colours and attributes). CLI captures use `-S - -E -` (whole scrollback); gui captures are the visible 200x50 screen. |
| `NN-name.txt` | same capture without `-e` (plain text) |
| `NN-name.cmd` | every action with a JST timestamp: the tmux start line, each command typed (`SEND`, typed with `send-keys -l` then `Enter`), raw keys (`KEYS`), notes, and the capture. `done=True after X s` is the time until the wait condition was met. |
| `NN-name.box.ansi`, `.box.txt` | gui captures only, derived by `driver/acs2utf8.py`: see "Line drawing" below |

All sessions: `tmux new -d -s s -x 200 -y 50 "bash -c '. /root/cap/env.sh; ...; exec lldb ...'"`, `default-terminal xterm-256color`, `TERM=xterm-256color` (`driver/tmux.conf`, `driver/env.sh`). Driver: `driver/tm.py`; Pod: `driver/pod.yaml`; setup: `driver/setup.sh`.

### Line drawing (read before rendering)

The LLDB build links the narrow `libncurses.so.6`, so the gui draws its borders with the DEC special graphics set: ncurses switches with SO (0x0E) and back with SI (0x0F), and the letters between them (`lqqk`, `x`, `` ` ``) stand for box characters. The `.ansi` files keep these bytes as tmux emitted them; the plain `.txt` files show the bare letters (`lqq<Sources>qqq`). `.box.ansi`/`.box.txt` replace only the characters between SO and SI by Unicode (`j┘ k┐ l┌ m└ n┼ q─ t├ u┤ v┴ w┬ x│ `◆ a▒ ~·`) and drop the SO/SI bytes; nothing else is changed. A renderer that does not implement SO/SI should use the `.box.ansi` files. (`NCURSES_NO_UTF8_ACS=1` was tried and made it worse: raw letters without SO, i.e. broken also on a real terminal, so it was not used.)

Nothing needed masking: the files contain no account ID, node name, private IP or GPU UUID (checked with grep).

## Captures

| # | Files | State | Commands | Time (JST) |
| --- | --- | --- | --- | --- |
| 0 | `00-env.txt`, `01-core-generate.log` | versions; core file produced | `CUDA_ENABLE_COREDUMP_ON_EXCEPTION=1 CUDA_COREDUMP_FILE=/cores/illegal-address.nvcudmp ./illegal-address-debug` (built `nvcc -G -g -gencode arch=compute_120,code=sm_120` from `examples/tools/gpu-debug/src/illegal-address.cu` of distai-platform main 23a6c05) → exit 134, 11,813,308-byte `.nvcudmp` | 22:45:24 |
| 1 | `01-core-cli` | post-mortem, CLI | `target create --core`, `thread list`, `bt`, `thread select 78`, `frame variable i q`, `register read PC errorPC`, `disassemble -p -c 6` | 22:49:51-22:50:25 |
| 2 | `02-core-gui` | post-mortem, default `gui` screen (thread 65 = first thread of the faulting warp; Variables pane `i = 64`) | `target create --core`, `gui` | 22:52:48-22:53:04 |
| 3 | `03-core-gui-nav` | same gui after navigating to thread #78 inside gui: Threads window has #78 frame #0 highlighted, the Sources pane annotates line 13 with `<<< Thread 78: CUDA Exception(30)...`, status line `Thread: 0x004e` — **but the Variables pane still shows thread 65's locals (`i = 64`)** | 5 x Tab (focus on Threads), 13 x Down, Right, Down | 22:53:18-22:55:19 |
| 4 | `04-core-gui-preselect` | gui entered after `thread select 78` in the CLI: Variables pane `i = 77`, `p`/`q = 0x10`, Sources marker on line 13 | `target create --core`, `thread select 78`, `gui` | 22:55:31-22:55:51 |
| 5 | `05-live-cli` | live, `-G` program stopped at `breakpoint set -n badStore` (the breakpoint resolves on the host stub first, then `1 location added` on the GPU); GPU stop at `illegal-address.cu:8`, 1024 threads | `breakpoint set -n badStore`, `run`, `target list`, `thread list`, `frame variable`, `target select 0`, `thread list` (CPU side: `stop reason = target sync with target #1`), `target select 1` | 22:56:20-22:57:07 |
| 6 | `06-live-gui` | gui at that breakpoint (GPU target) | `gui` | 22:57:32 |
| 7 | `07-tlx-cli` | TLX `add2_warp_specialized_kernel` at the kernel-name breakpoint: two groups of 10,496 threads, threadIdx 0-127 at `vector-add2.py:83` and 128-255 at `:71`, then the same views on thread #161 (block 0, threadIdx 128). `frame variable` is empty (Triton has no variables); R0-R3 `unavailable` at this PC, UR4 readable | `breakpoint set -n add2_warp_specialized_kernel`, `run`, `target list`, `thread list`, `frame variable`, `register read PC R0 R1 R2 R3 UR4`, `disassemble -p -c 12`, `source list`, `source list -l 69 -c 18`, `script ...` (to find the index of threadIdx 128 in block 0 = 161), `thread select 161`, same views, `thread select 1` | 22:58:01-22:59:53 |
| 8 | `08-tlx-gui-task-default`, `08-tlx-gui-task-warps4` | gui on thread #1 (Sources marker at line 83 with `<<< Thread 1: breakpoint 1.1`) and on thread #161 (marker at line 71, no annotation because that thread has no stop reason) | `gui`, Escape, `thread select 161`, `gui` | 23:00:22, 23:02:50 |
| 9 | `09-tlx-body-cli` | fresh session; line breakpoints in each task body: default task threadIdx 0-127 stop at line 89 (`output = x + y`), the `num_warps=4` task threadIdx 192-223 at line 96 (`output = a + b`) | `breakpoint set -n ...`, `run`, `breakpoint delete -f`, `breakpoint set -f vector-add2.py -l 89`, `... -l 96`, `continue`, `thread list`, `frame variable`, `register read PC`, `disassemble -p -c 6`, `thread select 481`, same, `thread select 1` | 23:13:36-23:14:48 |
| 10 | `10-tlx-body-gui-default`, `10-tlx-body-gui-warps4` | gui on thread #33 (line 89, `<<< Thread 33: breakpoint 2.1`) and on thread #481 (line 96) | `thread select 33`, `gui`, Escape, `thread select 481`, `gui` | 23:15:27, 23:15:55 |
| 11 | `11-triton-cli` | plain Triton (`tri_add.py`, system triton 3.6.0) stopped at a pending `.py` line breakpoint `tri_add.py:11`, 8192 threads | `breakpoint set -f tri_add.py -l 11`, `run`, `target list`, `thread list`, `frame variable`, `register read PC`, `disassemble -p -c 8`, `source info` | 23:16:19-23:17:02 |
| 12 | `12-triton-gui` | gui at that stop | `gui` | 23:17:27 |
| 91 | `91-oddity-cli-after-gui` | the CLI after leaving gui (session of 7/8): see oddity 2 | `breakpoint delete -f`, line breakpoints 89/96, `continue`, `thread list`, `script ...`, `thread select 481`, ... | 23:03-23:13 |

## Time until the GPU stopped

From typing `run` (or `continue`) to the stop line appearing in the pane. Each value includes a fixed 1.0 s settle wait of the driver after the match and up to 0.25 s polling, so the stop itself came about 1.0-1.25 s earlier.

| Program | Measured | Without LLDB (same Pod, whole program) |
| --- | --- | --- |
| `illegal-address-debug`, 4 x 256 threads, `run` → GPU breakpoint | 2.27 s | - |
| TLX `tlx_ws.py`, `run` → kernel breakpoint (82 blocks x 256 threads; Triton cache warm) | 12.91 s (first session), 10.85 s (second session) | 3.26 s |
| TLX, `continue` → line breakpoints 89/96 | 3.03 s (both sessions) | - |
| Triton `tri_add.py 3`, `run` → `.py` line breakpoint (64 x 128 threads) | 9.34 s | 3.92 s |

## Oddities seen

1. **gui Variables pane does not follow a thread change made inside gui** (`03`): selecting thread #78 and its frame #0 in the Threads window moves the Sources annotation and the status line to thread 78, but the Variables pane keeps thread 65's values (`i = 64`, `q = p`). Selecting the thread in the CLI before `gui` shows the right values (`04`).
2. **After leaving gui (Escape), the CLI loses its prompt and command echo** (`91`, also visible at the end of `08-...warps4.cmd`, where the prompt wait timed out after 120 s although the command ran): output still appears but `(lldb) <command>` lines are no longer drawn, only the status-line text is repeated. That is why 9/10 were redone in a fresh session.
3. **Status line shows an unrelated module name**: on the core file `memcpyA3DtoA3D.cubin │ CUDA Exception(30)...`, at live stops `deviceGraphScheduler.cubin │ breakpoint 1.1` (not `illegal-address.cubin` / `add2_warp_specialized_kernel.cubin`); before a target is created it reads `no target` (also after `target create --core`, until a command runs).
4. In the TLX session the gui status line shows `Thread: 0x06e1` for thread index #481: thread index IDs and the `tid` shown by gui differ for that kernel (they coincide for the small CUDA program, e.g. #78 = 0x004e).
5. The selected thread and the order of the thread groups at the line-breakpoint stop differ between runs (#1 = threadIdx 96 in session 7, #33 = threadIdx 96 in session 9), so the thread numbers in 9/10 are specific to that run.
6. Python under LLDB prints `Process NNNN stopped and restarted: thread 1 received signal: SIGCHLD` several times during start-up (TLX and Triton); harmless.
