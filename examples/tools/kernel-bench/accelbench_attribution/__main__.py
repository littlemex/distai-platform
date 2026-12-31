"""``python -m accelbench_attribution attribute ...``: the CLI entry point
of both extractors (RFC #169 section 14; the module name and verb are
PROVISIONAL -- see REPORT.md). Writes one ``accelbench/derived/v1alpha1``
file into the run directory layout of RFC #169 sections 7/8:
``<out-dir>/derived/<replica>-<attempt>/<n>.<extractor>.json``.

    python -m accelbench_attribution attribute --extractor nsys \\
        --run-id RUN --out-dir RUN_DIR --sqlite profile.sqlite

    python -m accelbench_attribution attribute --extractor cpu \\
        --run-id RUN --out-dir RUN_DIR --steps steps-rank0.jsonl \\
        --perf perf.script --pyspy pyspy.chrometrace.json \\
        --pyspy-sidecar pyspy.sidecar.json

Exit status: 0 on success, 1 when the extractor itself refuses the input
(for example an aggregated profile format, or a capture with no NVTX
tracing), 2 for invalid arguments.
"""

import argparse
import sqlite3
import sys

from . import cpu_attribution, derived, nsys_attribution
from .stepfiles import IntervalIndex, read_step_file

EXIT_OK, EXIT_REFUSED, EXIT_ARGS = 0, 1, 2


def _parser():
    p = argparse.ArgumentParser(prog="accelbench_attribution", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("attribute", help="attribute kernels (nsys) or CPU samples (cpu) to steps/phases")
    a.add_argument("--extractor", choices=("nsys", "cpu"), required=True)
    a.add_argument("--run-id", required=True)
    a.add_argument("--replica", default="0")
    a.add_argument("--attempt", default="0")
    a.add_argument("--out-dir", required=True, help="the run directory (holds derived/ next to it)")
    a.add_argument("--n", type=int, default=None, help="default: the next unused derived file number")
    a.add_argument("--sqlite", help="nsys: the `nsys export --type sqlite` database")
    a.add_argument("--steps", help="cpu: one rank's steps-rank<rank>.jsonl")
    a.add_argument("--perf", help="cpu: perf script output (perf record -k CLOCK_MONOTONIC)")
    a.add_argument("--pyspy", help="cpu: py-spy record --format chrometrace JSON")
    a.add_argument("--pyspy-sidecar", help="cpu: the capture-start sidecar for --pyspy (required with it)")
    a.add_argument("--report", help="the artifact this extractor read, for the derived file's sha256 "
                                     "(default: --sqlite, or --perf then --pyspy for cpu)")
    return p


def _run_nsys(opts):
    conn = sqlite3.connect(f"file:{opts.sqlite}?mode=ro", uri=True)
    try:
        data = nsys_attribution.attribute(conn)
    finally:
        conn.close()
    return data, nsys_attribution.DETAILS_SCHEMA, nsys_attribution.EXTRACTOR, nsys_attribution.EXTRACTOR_VERSION


def _run_cpu(opts, p):
    if not opts.perf and not opts.pyspy:
        p.error("--extractor cpu needs at least one of --perf or --pyspy")
    if opts.pyspy and not opts.pyspy_sidecar:
        p.error("--pyspy needs --pyspy-sidecar")
    import json

    _, intervals = read_step_file(opts.steps)
    index = IntervalIndex(intervals)
    samples = []
    if opts.perf:
        with open(opts.perf, encoding="utf-8") as f:
            samples.extend(cpu_attribution.parse_perf_script(f.read()))
    if opts.pyspy:
        with open(opts.pyspy_sidecar, encoding="utf-8") as f:
            capture_start_ns, _ = cpu_attribution.read_pyspy_sidecar(json.load(f))
        with open(opts.pyspy, encoding="utf-8") as f:
            samples.extend(cpu_attribution.parse_pyspy_chrometrace(json.load(f), capture_start_ns))
    data = cpu_attribution.attribute(index, samples)
    return data, cpu_attribution.DETAILS_SCHEMA, cpu_attribution.EXTRACTOR, cpu_attribution.EXTRACTOR_VERSION


def main(argv=None):
    p = _parser()
    opts = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    if opts.extractor == "nsys" and not opts.sqlite:
        p.error("--extractor nsys needs --sqlite")
    if opts.extractor == "cpu" and not opts.steps:
        p.error("--extractor cpu needs --steps")
    try:
        if opts.extractor == "nsys":
            data, details_schema, extractor, version = _run_nsys(opts)
        else:
            data, details_schema, extractor, version = _run_cpu(opts, p)
    except (nsys_attribution.NsysAttributionError, cpu_attribution.AggregatedFormatError) as e:
        print(f"{opts.extractor}-step-attribution: {e}", file=sys.stderr)
        return EXIT_REFUSED

    report_path = opts.report or opts.sqlite or opts.perf or opts.pyspy
    report_sha256 = derived.sha256_of_file(report_path)
    n = opts.n if opts.n is not None else derived.next_n(opts.out_dir, opts.replica, opts.attempt)
    env = derived.envelope(run_id=opts.run_id, replica=opts.replica, attempt=opts.attempt, n=n,
                            report_sha256=report_sha256, extractor=extractor, extractor_version=version,
                            details_schema=details_schema, data=data)
    out_path = derived.derived_path(opts.out_dir, opts.replica, opts.attempt, n, extractor)
    derived.write(out_path, env)
    print(out_path)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
