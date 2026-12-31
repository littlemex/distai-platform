# Real-capture test fixtures

These three files are copies, not reformats, of a real `perf script -k
CLOCK_MONOTONIC -g` run and a real `py-spy record --format chrometrace`
run against a vLLM `EngineCore` process, collected during issue #180's
end-to-end run. They exist so `test_cpu_attribution.py`'s "real capture"
tests exercise this module's parsers against actual tool output instead
of text written by hand to match the parser (review finding 22).

| File | What it is |
| --- | --- |
| `real-vllm-perf.script.sample.txt` | The first 400 lines of a real `perf script` capture. No `[cpu]` field, and the second column is a single thread id (`comm  tid  timestamp:  period event:`), not a `pid/tid` pair -- the default column set review finding 2 is about. |
| `real-vllm-pyspy.sample.json` | The first 500 events of a real `py-spy record --format chrometrace` capture, as a bare top-level JSON **list** of event objects (not `{"traceEvents": [...]}`) -- `"ph": "B"`/`"ph": "E"` begin/end pairs, not `"ph": "X"` complete events. |
| `real-vllm-pyspy.sidecar.json` | The real `--pyspy-sidecar` file written immediately before the `py-spy` run above, with one digit appended to `capture_start_CLOCK_MONOTONIC_ns` (an arbitrary offset from this machine's boot, with no meaning outside this file) so it is not a bare 12-digit number; `tests/0.static.sh` flags any 12-digit run as a possible AWS account id, and a real `CLOCK_MONOTONIC` reading can land on one by chance. Nothing else in this fixture set was changed. |

Collected with Nsight Systems `2025.6.3.541`, `py-spy` `0.4.4` and `perf`
`6.8.12`, against `vllm==0.34.0` serving `Qwen/Qwen2.5-0.5B-Instruct`.
Not copied here: the full `perf script` output (~45 MB) and the full
`.nsys-rep`/`.sqlite` captures from the same run (58 MB / 111.8 MB), both
well past "small, text".
