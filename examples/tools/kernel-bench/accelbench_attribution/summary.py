"""A short, human-readable summary of one ``attribute()`` result, printed
by the CLI (``__main__.py``) right after it writes the derived JSON file,
so that running ``accelbench_attribution attribute`` leaves more to read
than a bare file path.

This module renders the same ``data`` dict the derived file's own
``"data"`` field holds into plain text: per ``(step, phase)`` wall time,
kernel time, the non-kernel gap and how many times it ran (nsys), or the
sampled time and top CPU frames (cpu), and -- when ``attribute()`` found
one -- a ready-to-run ``kernel_bench bench`` command line built from the
single highest-time kernel that has a ``case_suggestion``, across every
interval (nsys only; the cpu extractors have no case_suggestion to offer,
since they report CPU frames, not GPU kernels). When no kernel has one
but the highest-time recognized op does have a stated
``case_suggestion_unavailable`` reason instead (for example a real vLLM
paged-attention call, which no ``kernel_bench`` case can express), that
reason is printed instead of the generic "re-run with
--pytorch=autograd-shapes-nvtx" suggestion, which would be misleading
when the real gap is structural, not missing data.

Imports nothing beyond the standard library.
"""

TOP_ROWS = 5


def _label(step, phase):
    if step is None:
        return "unattributed"
    return f"step {step}" + (f" / phase {phase}" if phase is not None else "")


def _kernel_bench_command(case_suggestion):
    """``(command, note)``: a copy-paste ``python -m kernel_bench bench``
    command line from one ``case_suggestion`` dict (``{"op", "shapes",
    "dtype", "layout", ["observed_dtype"]}``, ``nsys_attribution.
    _case_suggestion``'s own return shape), and ``note`` (``None``, or a
    one-line caveat to print alongside it).

    ``--layout`` is never included: this suggestion never carries one
    with any confidence (``_case_suggestion``'s own docstring). When
    ``dtype`` is ``None`` (the kernel's own name did not plainly say
    ``bf16``/``fp16``), ``--dtype`` is left out of the command too --
    ``kernel_bench``'s own CLI default (``bf16``) applies instead of a
    guess -- and ``note`` says so, naming ``observed_dtype`` when one was
    read from the kernel's name."""
    cmd = f"python -m kernel_bench bench --op {case_suggestion['op']} --shapes {case_suggestion['shapes']}"
    dtype = case_suggestion.get("dtype")
    if dtype is not None:
        return f"{cmd} --dtype {dtype}", None
    observed = case_suggestion.get("observed_dtype")
    note = ("dtype is not known with confidence, so --dtype is left out above (kernel_bench's "
            "own default, bf16, applies); check the real tensors before trusting it")
    if observed is not None:
        note += f" -- the kernel's own name mentions {observed!r}, which is not bf16 or fp16"
    return cmd, note


def render_nsys_summary(data):
    """``data``: an ``nsys_attribution.attribute()`` result. See the
    module docstring."""
    lines = ["nsys-step-attribution summary"]
    best = None  # (time_ms, step, phase, kernel_row)
    unavailable = None  # (time_ms, kernel_row) -- highest-time kernel with a stated reason instead
    for row in data["per_interval"]:
        lines.append(f"\n{_label(row['step'], row['phase'])}:")
        gap = row["non_kernel_gap_per_execution_ms"]
        # None only when executions is 0 (nsys_attribution.attribute's own
        # docstring): an interval a device op was attributed to by launch
        # time, but the seeding loop above never counted an occurrence
        # for (time-tagged seeding and time-overlap device-op attribution
        # can disagree on an untagged phase that opens before the step it
        # ends up folded into). Rendered as "n/a" rather than crashing
        # ":.3f" on None.
        gap_text = f"{gap:.3f}ms" if gap is not None else "n/a (0 executions)"
        lines.append(f"  wall={row['wall_time_ms']:.3f}ms kernel={row['kernel_time_ms']:.3f}ms "
                      f"non_kernel_gap_per_execution={gap_text} "
                      f"calls={row['executions']}")
        for k in row["top_kernels"][:TOP_ROWS]:
            aten = f" aten_op={k['aten_op']} shapes={k['aten_shapes']}" if k["aten_op"] else ""
            lines.append(f"    {k['time_ms']:.3f}ms x{k['count']} {k['name']}{aten}")
        # The highest-time case_suggestion can sit outside the printed top
        # TOP_ROWS lines (a derived file keeps up to 10 top_kernels per
        # interval), so this scans every kernel in the interval, not only
        # the ones just printed above.
        for k in row["top_kernels"]:
            if k["case_suggestion"] is not None and (best is None or k["time_ms"] > best[0]):
                best = (k["time_ms"], row["step"], row["phase"], k)
            elif k.get("case_suggestion_unavailable") and (unavailable is None or k["time_ms"] > unavailable[0]):
                unavailable = (k["time_ms"], k)
    if data["unattributed"]["device_ops"]:
        lines.append(f"\n{_label(None, None)}: {data['unattributed']['device_ops']} device ops "
                      f"({data['unattributed']['kernel_time_ms']:.3f}ms kernel time)")
    if best is not None:
        _, step, phase, k = best
        cmd, note = _kernel_bench_command(k["case_suggestion"])
        lines.append(f"\nTry the highest-time suggested kernel in isolation "
                      f"({_label(step, phase)}, {k['name']}):")
        lines.append(f"  {cmd}")
        if note:
            lines.append(f"  note: {note}")
    elif unavailable is not None:
        # A recognized op with a specific, stated reason no kernel_bench case can
        # express it (``_case_suggestion``'s own docstring) -- distinct from "no op
        # recognized at all": printing the generic re-run-with-autograd-shapes advice
        # here would be actively misleading, since the capture already has shapes and
        # the gap is structural, not missing data.
        lines.append(f"\nNo kernel_bench case could be suggested for the highest-time "
                      f"recognized op ({unavailable[1]['name']}):")
        lines.append(f"  {unavailable[1]['case_suggestion_unavailable']}")
    else:
        lines.append("\nNo kernel in this capture mapped onto a kernel_bench case (no "
                      "case_suggestion); re-run `nsys profile` with --pytorch=autograd-shapes-nvtx "
                      "if this capture did not have it, or see accelbench_attribution/README.md's "
                      "\"Capturing a kernel's own PyTorch op and input shapes\" section.")
    return "\n".join(lines)


def render_cpu_summary(data):
    """``data``: a ``cpu_attribution.attribute_perf()`` or
    ``attribute_pyspy()`` result (``data["source"]`` is ``"perf"`` or
    ``"pyspy"``). See the module docstring."""
    lines = [f"{data['source']}-step-attribution summary"]
    for row in data["per_interval"]:
        lines.append(f"\n{_label(row['step'], row['phase'])}:")
        if data["source"] == "perf":
            sampled_ms = f"{row['sampled_ms']:.3f}ms" if row["sampled_ms"] is not None else "unknown"
            lines.append(f"  samples={row['samples']} (~{sampled_ms})")
            lines.append("  top CPU frames (leaf, by sample count):")
            for f in row["top_frames"][:TOP_ROWS]:
                share = f"{f['share'] * 100:.1f}%" if f["share"] is not None else "?"
                lines.append(f"    {f['count']} samples ({share}) {f['frame']}")
        else:
            lines.append(f"  sampled={row['sampled_ms']:.3f}ms")
            lines.append("  top CPU frames (leaf, by sampled time):")
            for f in row["top_frames_leaf"][:TOP_ROWS]:
                share = f"{f['share'] * 100:.1f}%" if f["share"] is not None else "?"
                lines.append(f"    {f['time_ms']:.3f}ms ({share}) {f['frame']}")
    unattr = data["unattributed"]
    key = "samples" if data["source"] == "perf" else "sampled_ms"
    if unattr.get(key):
        lines.append(f"\n{_label(None, None)}: {unattr[key]} outside every step/phase interval")
    return "\n".join(lines)


def render_summary(data):
    """Dispatch on ``data``'s own shape: ``nsys_attribution.attribute()``
    results have no ``"source"`` key at all (always nsys); ``cpu_
    attribution``'s two extractors both set ``"source"`` to ``"perf"`` or
    ``"pyspy"``."""
    if "source" in data:
        return render_cpu_summary(data)
    return render_nsys_summary(data)
