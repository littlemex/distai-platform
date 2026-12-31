"""The profile mode: one (implementation, shape) under Nsight Systems, or,
when asked for, Nsight Compute.

The profiler runs a child ``bench`` process of this package. The child warms
the implementation up (compilation and autotuning happen there) and then
calls ``cudaProfilerStart`` before its timed rounds and ``cudaProfilerStop``
after them, with an NVTX range ``kernel_bench/IMPL/roundN`` around every
measurement; the profilers capture only that range. The report is written
next to the result records as ``RUN_ID-IMPL-SHAPE.nsys-rep`` (or
``.ncu-rep``, or ``.ncu-repz`` from the Nsight Compute releases that write
a compressed report), and the child's records get a ``profile`` block that names it
and its SHA-256, under the same ``run_id``.
"""

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys

from . import envinfo, impls
from ... import record

PROFILERS = ("nsys", "ncu")
# The report names a profiler may write for ``-o``/``--export BASE``, the
# default first. Nsight Compute 2026.4 writes ``BASE.ncu-repz`` (compressed);
# 2026.1 writes ``BASE.ncu-rep``.
EXTENSIONS = {"nsys": (".nsys-rep",), "ncu": (".ncu-rep", ".ncu-repz")}


def written_report(base, profiler):
    """The report the profiler wrote for ``base``, or None."""
    for ext in EXTENSIONS[profiler]:
        if os.path.exists(base + ext):
            return base + ext
    return None

NCU_PERMISSION = (
    "Nsight Compute needs the GPU performance counters, and this node's NVIDIA driver restricts them to "
    "administrators (RmProfilingAdminOnly: 1 in /proc/driver/nvidia/params). See README.md, Permissions"
)


def tool(name):
    env = os.environ.get("KERNEL_BENCH_" + name.upper())
    return env if env else shutil.which(name)


def tool_version(path):
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[-1] if lines else None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)


def child_args(opts, child_out):
    args = [
        sys.executable, "-m", "kernel_bench", "bench",
        "--op", opts.op, "--impl", opts.impls[0], "--shapes", opts.shape_token,
        "--dtype", opts.dtype, "--dist", opts.dists[0], "--seed", str(opts.seed),
        "--layout", opts.layout, "--attn-layout", opts.attn_layout,
        "--phase", opts.phase, "--mask", opts.mask,
        "--rounds", str(opts.rounds), "--warmup", str(opts.warmup),
        "--timer", opts.timer, "--accuracy", opts.accuracy, "--target-ms", str(opts.target_ms),
        "--run-id", opts.run_id, "--attempt", opts.attempt, "--out", child_out, "--no-stdout",
        "--profile-capture", "--record-mode", "profile",
    ]
    if opts.launches:
        args += ["--launches", str(opts.launches)]
    if opts.replica is not None:
        args += ["--replica", str(opts.replica)]
    if opts.origin is not None:
        # The parent already resolved --origin/ACCELBENCH_ORIGIN_RUN_ID/an
        # inherited workload id into opts.origin_run_id; the *raw*
        # --origin is forwarded here (review finding 4), not the resolved
        # one, so the child's own _finish_case_opts resolves it exactly
        # the way a bare ``profile --origin`` on the command line would,
        # including the single-case acceptance rule (RFC #169 section 4).
        args += ["--origin", opts.origin]
    return args


def profiler_args(opts, exe, base):
    if opts.profiler == "nsys":
        return [exe, "profile", "--trace=cuda,nvtx", "--sample=none", "--cpuctxsw=none",
                "--capture-range=cudaProfilerApi", "--capture-range-end=stop",
                "--force-overwrite=true", "-o", base]
    return [exe, "--profile-from-start", "off", "--target-processes", "all", "--nvtx",
            "--set", opts.ncu_set, "--launch-count", str(opts.ncu_launch_count),
            "--force-overwrite", "--export", base]


def run(opts, writer):
    """Profile one (implementation, shape); write its records. Returns the
    child's exit status (0 when it and the profiler succeeded)."""
    from ...runner import Context
    # Lazy, and from this package's own (already-initialized-by-now)
    # __init__ rather than a parameter: by the time this runs, ``--backend``
    # has already resolved to this very module's own BACKEND (``profile_run``
    # is only ever this cuda backend's, cli.py already checked
    # ``supports_profiling`` against the chosen backend before calling in).
    # A plain top-of-file import would deadlock: __init__.py imports this
    # module while assembling BACKEND, before BACKEND exists.
    from . import BACKEND

    os.makedirs(opts.out_dir, exist_ok=True)
    impl = impls.by_name(opts.op, opts.impls[0])
    shape = opts.shapes[0]
    base = os.path.join(opts.out_dir, safe_name(f"{opts.run_id}-{impl.name}-{shape.id}"))
    report = base + EXTENSIONS[opts.profiler][0]
    child_out = base + ".child.jsonl"
    exe = tool(opts.profiler)
    # accelbench/v1alpha1's ``profile`` field (RFC #169 section 4); the
    # report itself goes to ``artifacts[]`` (section 8), not here.
    info = {
        "tool": opts.profiler,
        "tool_version": tool_version(exe) if exe else None,
        "capture": "cudaProfilerStart/Stop around the timed rounds; NVTX ranges kernel_bench/IMPL/roundN",
        "clock_control": "boost" if opts.profiler == "ncu" else None,
        "command": None,
        "returncode": None,
        "coexistence": None,
    }
    if opts.profiler == "ncu":
        info["ncu_set"] = opts.ncu_set
        info["ncu_launch_count"] = opts.ncu_launch_count
    opts.profile_info = info
    report_basename = os.path.basename(report)

    def fail(message):
        ctx = Context(opts, BACKEND)
        writer.write(ctx.error(impl, shape, {"requested": opts.layout if opts.op == "gemm" else opts.attn_layout},
                               message))
        return 1

    if exe is None:
        return fail(f"{opts.profiler} not found (set KERNEL_BENCH_{opts.profiler.upper()} or put it on PATH)")
    if opts.profiler == "ncu" and envinfo.profiling_admin_only() and os.geteuid() != 0:
        return fail(NCU_PERMISSION)

    for path in [child_out] + [base + ext for ext in EXTENSIONS[opts.profiler]]:
        if os.path.exists(path):
            os.remove(path)
    command = profiler_args(opts, exe, base) + child_args(opts, child_out)
    info["command"] = " ".join(shlex.quote(c) for c in command)
    print("kernel-bench: " + info["command"], file=sys.stderr, flush=True)
    proc = subprocess.run(command, stdout=sys.stderr, check=False)
    info["returncode"] = proc.returncode

    children = record.read_jsonl(child_out) if os.path.exists(child_out) else []
    if proc.returncode == 3 and children and all(record.is_skipped(r) for r in children):
        # Exit status 3 of the child: the implementation cannot run here, so
        # nothing was timed and no report is expected (cli.exit_status).
        for rec in children:
            rec["profile"] = dict(info)
            rec["artifacts"] = []
            writer.write(rec)
        os.remove(child_out)
        return 3
    problem = None
    # Exit status 1 of the child means "a record has an error or a failed
    # accuracy check" (cli.py); those records say so themselves, and the
    # others keep their timing. Any other status, or 1 without such a
    # record, is a failure of the profiled process as a whole.
    explained = proc.returncode == 1 and any(record.has_error(r) for r in children)
    if proc.returncode != 0 and not explained:
        problem = f"the profiled process exited with status {proc.returncode}"
    written = written_report(base, opts.profiler)
    report_artifact = None
    if written is None:
        names = " or ".join(os.path.basename(base + ext) for ext in EXTENSIONS[opts.profiler])
        problem = (problem + "; " if problem else "") + f"{opts.profiler} wrote no report {names}"
        if opts.profiler == "ncu":
            problem += " (when the output above says ERR_NVGPUCTRPERM: " + NCU_PERMISSION + ")"
    else:
        # The report goes to artifacts[], not into the profile field itself
        # (RFC #169 section 8).
        report_artifact = {
            "path": os.path.basename(written), "sha256": _sha256(written), "bytes": os.path.getsize(written),
            "kind": "profile-report", "tool": opts.profiler, "tool_version": info.get("tool_version"),
        }
    if not children:
        return fail(problem or "the profiled process wrote no record")
    for rec in children:
        rec["profile"] = dict(info)
        rec["artifacts"] = [report_artifact] if report_artifact else []
        if problem and rec["error"] is None:
            # A record with an error has no timing result (record.py); the
            # rounds stay in timing.ms_rounds.
            rec["error"] = problem
            for key in record.TIMING_RESULT:
                rec[key] = None
        writer.write(rec)
    if os.path.exists(child_out):
        os.remove(child_out)
    return 0 if problem is None and not any(record.has_error(r) for r in children) else 1
