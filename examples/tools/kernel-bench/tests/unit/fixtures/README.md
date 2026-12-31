# Real-capture test fixtures

These files are copies, or small cuts, not reformats, of real profiler
output, collected during issue #180's end-to-end run. They exist so this
directory's "real capture" tests exercise this module's parsers against
actual tool output instead of text written by hand to match the parser
(review finding 22) -- the second round of review found that a
hand-written fixture had itself quietly drifted from a real capture's own
`globalPid` encoding (finding 1: every kernel in a real run went
unattributed), exactly the class of bug a hand-written fixture hides.

| File | What it is |
| --- | --- |
| `real-vllm-perf.script.sample.txt` | The first 400 lines of a real `perf script` capture. No `[cpu]` field, and the second column is a single thread id (`comm  tid  timestamp:  period event:`), not a `pid/tid` pair -- the default column set review finding 2 is about. |
| `real-vllm-pyspy.sample.json` | The first 500 events of a real `py-spy record --format chrometrace` capture, as a bare top-level JSON **list** of event objects (not `{"traceEvents": [...]}`) -- `"ph": "B"`/`"ph": "E"` begin/end pairs, not `"ph": "X"` complete events. |
| `real-vllm-pyspy.sidecar.json` | The real `--pyspy-sidecar` file written immediately before the `py-spy` run above, with one digit appended to `capture_start_CLOCK_MONOTONIC_ns` (an arbitrary offset from this machine's boot, with no meaning outside this file) so it is not a bare 12-digit number; `tests/0.static.sh` flags any 12-digit run as a possible AWS account id, and a real `CLOCK_MONOTONIC` reading can land on one by chance. Nothing else in this fixture set was changed. |
| `real-train.sqlite.sql` | A SQL dump (`INSERT INTO ... VALUES (...)` statements, no `CREATE TABLE` -- `test_nsys_real_capture.py` supplies a minimal one with only the columns this module reads) of a cut of a real Nsight Systems `2025.6.3` SQLite export (`nsys export --type sqlite`) of a short real training run on an EKS GPU node, captured during the e2e worker's second review round. 300 `CUPTI_ACTIVITY_KIND_KERNEL` rows (the first, by start time -- every kernel this run's capture has within its first roughly 300ms), every `CUPTI_ACTIVITY_KIND_MEMCPY` (14) and the first 50 `CUPTI_ACTIVITY_KIND_MEMSET` rows, every `NVTX_EVENTS` row (324 -- all 80 `accelbench.step` ranges, all 240 `accelbench.phase.*` ranges across 3 phases, and the 4 `NvtxDomainCreate` rows that name them), the matching `CUPTI_ACTIVITY_KIND_RUNTIME` row for every kept kernel/memcpy/memset row (364, joined by `correlationId`), and only the `StringIds`/`ENUM_NSYS_EVENT_TYPE` rows those kept rows actually reference (111 and 2). 1,165 real data rows, 1,183 lines, 173 KiB -- "a few hundred rows... under a size you justify" (the coordinator's own brief for this fixture): small enough to read in one sitting, and every row it has is either load-bearing for `test_nsys_real_capture.py`'s own assertions or a foreign key one of those rows needs resolved (a `StringIds`/`correlationId` row with nothing pointing at it would not be caught by any test and is not included). Contains no path, hostname, account id or private repository name: every kernel name is a standard PyTorch/CUDA/cuBLAS/CUTLASS symbol (`at::native::vectorized_elementwise_kernel`, `cutlass::Kernel2<...>`, `ampere_sgemm_32x128_tn`, ...), and the only 12+-digit numbers are `globalTid`/`globalPid`/timestamp values, not account ids. |
| `real-vllm-varlen-fwd.samples.json` | Two exact `_vllm_fa2_C::varlen_fwd` NVTX range texts (the `--pytorch=autograd-shapes-nvtx` text format this module's `_parse_aten_text` reads), copied verbatim out of the e2e worker's third real-GPU round (`round3/fixtures/varlen_fwd_curated.json` and `round3/fixtures/varlen_fwd_samples_all168.json`, 168 distinct real call shapes collected against `vllm==0.34.0` paged attention). One many-sequence sample (`sizes[4]` / `cu_seqlens_q` has shape `[257]`, i.e. 256 sequences packed into one call, 512 tokens total) and one single-sequence sample (`sizes[4]` shape `[2]`, 1 sequence, 1 token -- an ordinary decode step). Exist because the third round's own real capture showed `sizes[1]`/`sizes[2]` are the paged KV-cache buffer `[num_blocks, block_size, 2, head_dim]`, not a per-call key tensor as an earlier, hand-written assumption had it (that assumption never fired against a real capture, so no prior fixture caught it) -- these two drive `_case_suggestion` end to end against real text instead of a shape list written to match the fix. Nothing in either sample was edited beyond copying it out of its source file. |

Collected with Nsight Systems `2025.6.3.541`, `py-spy` `0.4.4` and `perf`
`6.8.12`, against `vllm==0.34.0` serving `Qwen/Qwen2.5-0.5B-Instruct`
(`real-vllm-*`) or a short PyTorch training loop on an EKS GPU node
(`real-train.sqlite.sql`). Not copied here: the full `perf script` output
(~45 MB) and the full `.nsys-rep`/`.sqlite` captures from either run (58
MB / 111.8 MB for the vLLM run; the training run's own full
`train.sqlite` is 1.59 MB), all well past "small, text".
