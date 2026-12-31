"""``python -m accelbench_attribution attribute ...``: the CLI entry point
of both extractors (RFC #169 section 14; the module name and verb are
PROVISIONAL -- see REPORT.md). Writes one ``accelbench/derived/v1alpha1``
file into the run directory layout of RFC #169 sections 7/8 per source
read (nsys: one file; cpu: one file per ``--perf``/``--pyspy`` given --
review finding 12/16, see ``cpu_attribution.py``'s module docstring):
``<out-dir>/derived/<replica>-<attempt>/<n>/<extractor>-<extractor_version>.json``
(``kernel_bench.ids.derived_path``, review finding 16).

    python -m accelbench_attribution attribute --extractor nsys \\
        --run-id RUN --out-dir RUN_DIR --sqlite profile.sqlite --report profile.nsys-rep

    python -m accelbench_attribution attribute --extractor cpu \\
        --run-id RUN --out-dir RUN_DIR --steps steps-rank0.jsonl \\
        --perf perf.script --pyspy pyspy.chrometrace.json \\
        --pyspy-sidecar pyspy.sidecar.json

Exit status: 0 on success, 1 when the extractor itself refuses the input
(for example an aggregated profile format, or a capture with no NVTX
tracing), 2 for invalid arguments (including an invalid ``--run-id``,
``--replica`` or ``--attempt`` -- review finding 19).
"""

import argparse
import json
import sqlite3
import sys

from kernel_bench import ids as kb_ids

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
    a.add_argument("--pid", type=int, default=None,
                    help="cpu/perf: filter samples to this process id (default: the step file's "
                         "own pid, from its first interval line)")
    a.add_argument("--include-other-processes", action="store_true",
                    help="cpu/perf: do not filter perf samples by process id")
    a.add_argument("--pyspy", help="cpu: py-spy record --format chrometrace JSON")
    a.add_argument("--pyspy-sidecar", help="cpu: the capture-start sidecar for --pyspy (required with it)")
    a.add_argument("--report", help="the artifact this extractor read, for the derived file's sha256 "
                                     "(nsys: required, the .nsys-rep; cpu: defaults to --perf/--pyspy "
                                     "itself, one per source)")
    return p


def _validate_ids(opts, p):
    try:
        kb_ids.validate_run_id(opts.run_id)
        kb_ids.validate_run_id(opts.replica)
        kb_ids.validate_run_id(opts.attempt)
    except kb_ids.RunIdentityError as e:
        p.error(str(e))


def _run_nsys(opts, p):
    if not opts.report:
        p.error("--extractor nsys needs --report (the .nsys-rep this --sqlite export came from; "
                "review finding 16: without it, the derived file's sha256 would silently name the "
                "SQLite export instead of the report named in the record's artifacts[])")
    conn = sqlite3.connect(f"file:{opts.sqlite}?mode=ro", uri=True)
    try:
        data = nsys_attribution.attribute(conn)
    finally:
        conn.close()
    report_sha256 = derived.sha256_of_file(opts.report)
    yield data, nsys_attribution.DETAILS_SCHEMA, nsys_attribution.EXTRACTOR, nsys_attribution.EXTRACTOR_VERSION, \
        report_sha256


def _run_cpu(opts, p):
    if not opts.perf and not opts.pyspy:
        p.error("--extractor cpu needs at least one of --perf or --pyspy")
    if opts.pyspy and not opts.pyspy_sidecar:
        p.error("--pyspy needs --pyspy-sidecar")
    _, intervals = read_step_file(opts.steps)
    index = IntervalIndex(intervals)
    if opts.perf:
        pid = opts.pid
        if pid is None and not opts.include_other_processes and intervals:
            pid = intervals[0].get("pid")
        with open(opts.perf, encoding="utf-8") as f:
            samples = cpu_attribution.parse_perf_script(f.read())
        data = cpu_attribution.attribute_perf(index, samples, pid=None if opts.include_other_processes else pid)
        report_path = opts.report or opts.perf
        yield data, cpu_attribution.DETAILS_SCHEMA, cpu_attribution.EXTRACTOR, cpu_attribution.EXTRACTOR_VERSION, \
            derived.sha256_of_file(report_path)
    if opts.pyspy:
        with open(opts.pyspy_sidecar, encoding="utf-8") as f:
            capture_start_ns, uncertainty_ns = cpu_attribution.read_pyspy_sidecar(json.load(f))
        with open(opts.pyspy, encoding="utf-8") as f:
            spans = cpu_attribution.parse_pyspy_chrometrace(json.load(f), capture_start_ns)
        data = cpu_attribution.attribute_pyspy(index, spans, uncertainty_ns=uncertainty_ns)
        report_path = opts.report or opts.pyspy
        yield data, cpu_attribution.DETAILS_SCHEMA, cpu_attribution.EXTRACTOR, cpu_attribution.EXTRACTOR_VERSION, \
            derived.sha256_of_file(report_path)


def main(argv=None):
    p = _parser()
    opts = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    _validate_ids(opts, p)
    if opts.extractor == "nsys" and not opts.sqlite:
        p.error("--extractor nsys needs --sqlite")
    if opts.extractor == "cpu" and not opts.steps:
        p.error("--extractor cpu needs --steps")
    record_id = kb_ids.derived_record_id(opts.run_id, opts.replica, opts.attempt)
    try:
        results = list(_run_nsys(opts, p) if opts.extractor == "nsys" else _run_cpu(opts, p))
    except (nsys_attribution.NsysAttributionError, cpu_attribution.AggregatedFormatError) as e:
        print(f"{opts.extractor}-step-attribution: {e}", file=sys.stderr)
        return EXIT_REFUSED

    if opts.n is not None and len(results) > 1:
        p.error("--n names one file; --extractor cpu with both --perf and --pyspy writes one file "
                "per source, so --n cannot be given with both (let each pick its own next number)")

    for data, details_schema, extractor, version, report_sha256 in results:
        n = opts.n if opts.n is not None else derived.next_n(opts.out_dir, opts.replica, opts.attempt)
        env = derived.envelope(record_id=record_id, report_sha256=report_sha256, extractor=extractor,
                                extractor_version=version, details_schema=details_schema, data=data)
        out_path = derived.derived_path(opts.out_dir, opts.replica, opts.attempt, n, extractor, version)
        derived.write(out_path, env)
        print(out_path)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
